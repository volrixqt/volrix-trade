import hmac
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.attributes import set_committed_value

from ...config.settings import settings
from ...database import auth as queries
from ...database import session_store
from ...database import tokens as token_queries
from ...database.session import (
    MCP_PATH,
    READ_TOOL_CALL,
    Db,
    ReadSessionLocal,
    engine,
    read_session,
    utcnow,
    write_session,
)
from ...exceptions.errors import FieldErrors
from ...models import OWNER_ID, ApiToken, User
from ...schemas.auth import (
    MAX_PASSWORD_LENGTH,
    LoginOut,
    LoginRequest,
    PasswordChange,
    SetupRequest,
    SetupStatus,
    UserOut,
)
from ..updates import post_update
from . import throttle
from .client import client_address, is_https, request_origin
from .security import (
    hash_password_bounded,
    hash_token,
    needs_rehash,
    verify_password_bounded,
)

SESSION_COOKIE = "volrix_session"
HOST_SESSION_COOKIE = "__Host-" + SESSION_COOKIE

ALREADY_SET_UP = "This workspace already has an owner. Sign in instead."
BAD_CREDENTIALS = "Email or password is incorrect."
SIGN_IN_REQUIRED = "Sign in to continue."
READ_ONLY_TOKEN = "This API token can only read. Use a token with full access to change anything."
SESSION_ONLY = "Sign in to Volrix Trade in a browser to do this. API tokens and assistants can't."
SETUP_CODE_KEY = "setup_code"
SETUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
WRONG_PASSWORD = "The password is incorrect."
WRONG_SETUP_CODE = "That setup code isn't right. Use the one the installer printed."
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
RESOURCE_METADATA = "/.well-known/oauth-protected-resource"
TOKEN_SCOPE = "volrix.token_scope"
INTERNAL_AUTH = "volrix.internal_auth"
DUMMY_PASSWORD = "volrix-timing-equaliser"
READ = "read"
FULL = "full"

log = logging.getLogger("volrix.auth")


def _public(user: User) -> UserOut:
    return UserOut(email=user.email, created_at=user.created_at)


_dummy: dict[str, str] = {}


async def _dummy_hash() -> str:
    digest = _dummy.get(DUMMY_PASSWORD)
    if digest is None:
        digest = _dummy.setdefault(DUMMY_PASSWORD, await hash_password_bounded(DUMMY_PASSWORD))
    return digest


def _secure(request: Request | None) -> bool:
    if settings.cookie_secure:
        return True
    return request is not None and is_https(request.headers)


def _set_session_cookie(response: Response, token: str, request: Request | None = None) -> None:
    secure = _secure(request)
    response.set_cookie(
        HOST_SESSION_COOKIE if secure else SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_hours * 3600,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    if secure:
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=True, samesite="lax")


def _clear_session_cookie(response: Response, request: Request | None = None) -> None:
    secure = _secure(request)
    if secure:
        response.delete_cookie(HOST_SESSION_COOKIE, path="/", httponly=True, secure=True, samesite="lax")
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=secure, samesite="lax")


def _client(request: Request) -> str:
    return client_address(request)


def _presented(request: Request) -> list[tuple[str, bool]]:
    found = []
    for name, prefixed in ((HOST_SESSION_COOKIE, True), (SESSION_COOKIE, False)):
        token = request.cookies.get(name)
        if token:
            found.append((token, prefixed))
    return found


async def _session(request: Request) -> session_store.Session | None:
    for token, prefixed in _presented(request):
        session = await session_store.find(request, token)
        if session is not None and (prefixed or not session.host_cookie):
            return session
    return None


def _clearing_cookie_header(request: Request | None = None) -> str:
    response = Response()
    if request is not None and request.cookies.get(HOST_SESSION_COOKIE):
        response.delete_cookie(HOST_SESSION_COOKIE, path="/", httponly=True, secure=True, samesite="lax")
    else:
        response.delete_cookie(
            SESSION_COOKIE, path="/", httponly=True, secure=_secure(request), samesite="lax"
        )
    return response.headers["set-cookie"]


def new_setup_code() -> str:
    letters = "".join(secrets.choice(SETUP_CODE_ALPHABET) for _ in range(12))
    return "-".join(letters[i : i + 4] for i in range(0, 12, 4))


def normal_setup_code(text: str) -> str:
    return "".join(text.split()).replace("-", "").upper()


async def setup_code_hash(db: Db) -> str | None:
    row = await queries.setting_by_key(db, SETUP_CODE_KEY)
    if row is None:
        return None
    try:
        value = json.loads(row.value)
    except ValueError:
        return None
    digest = value.get("hash") if isinstance(value, dict) else None
    return digest if isinstance(digest, str) and digest else None


async def start_session(request: Request, user_id: int, *, two_factor: bool = False) -> str:
    return await session_store.create(
        request,
        user_id,
        ip=_client(request),
        user_agent=request.headers.get("user-agent", ""),
        two_factor=two_factor,
        host_cookie=_secure(request),
    )


def current_session_key(request: Request) -> str | None:
    presented = _presented(request)
    return session_store.session_key(presented[0][0]) if presented else None


API_TOKEN_PREFIX = "vt_"
TOKEN_TOUCH_SECONDS = 60
INTERNAL_OWNER = "volrix.internal_owner"


async def token_row(db: Db, header: str | None) -> ApiToken | None:
    scheme, _, value = (header or "").partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(API_TOKEN_PREFIX):
        return None
    row = await queries.token_by_hash(db, hash_token(value))
    now = utcnow()
    if row is None or (row.expires_at is not None and row.expires_at <= now):
        return None
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() > TOKEN_TOUCH_SECONDS:
        await _note_token_use(db, row, now)
    return row


async def _note_token_use(db: Db, row: ApiToken, now: datetime) -> None:
    if db.in_transaction():
        await db.commit()
    try:
        async with write_session(db) as writer:
            await token_queries.touch_token(writer, row.id, now)
            await writer.commit()
    except OperationalError:
        log.info("Skipped recording an API token's last use: the database was busy")
        return
    set_committed_value(row, "last_used_at", now)


def _scope(request: Request) -> dict:
    return getattr(request, "scope", {})


def reads_only(request: Request) -> bool:
    if request.method in SAFE_METHODS or _scope(request).get(READ_TOOL_CALL) is True:
        return True
    return request.url.path.rstrip("/") == MCP_PATH


def mcp_challenge(request: Request) -> str:
    metadata = f"{request_origin(request.headers)}{RESOURCE_METADATA}{MCP_PATH}"
    return f'Bearer resource_metadata="{metadata}"'


def token_scope(request: Request) -> str | None:
    return _scope(request).get(TOKEN_SCOPE)


@asynccontextmanager
async def _reader(db: Db):
    if db.bind is engine or not db.in_transaction():
        async with read_session(db) as reader:
            yield reader
        return
    yield db


async def _session_user(request: Request, db: Db) -> tuple[User | None, bool]:
    if not _presented(request):
        return None, False
    try:
        session = await _session(request)
    except session_store.StoreUnavailable:
        return None, True
    if session is None:
        return None, False
    async with _reader(db) as reader:
        return await queries.user_by_id(reader, session.user_id), False


def _internal(request: Request) -> User | None:
    given = _scope(request).get(INTERNAL_AUTH)
    if not isinstance(given, tuple) or len(given) != 2 or given[0] is None:
        return None
    user, scope = given
    if scope is not None and scope != FULL and not reads_only(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, READ_ONLY_TOKEN)
    if scope is not None:
        _scope(request)[TOKEN_SCOPE] = scope
    return user


async def _token_user(request: Request, db: Db) -> tuple[User | None, str | None]:
    header = request.headers.get("authorization")
    if not header:
        return None, None
    async with _reader(db) as reader:
        row = await token_row(reader, header)
        if row is None:
            return None, None
        return await queries.user_by_id(reader, row.user_id), row.scope


async def _internal_owner(request: Request, db: Db) -> User | None:
    if _scope(request).get(INTERNAL_OWNER) is not True:
        return None
    async with _reader(db) as reader:
        return await queries.user_by_id(reader, OWNER_ID)


async def current_user(request: Request, db: Db) -> User:
    user = _internal(request)
    if user is not None:
        return user
    user, unavailable = await _session_user(request, db)
    if user:
        return user
    user, scope = await _token_user(request, db)
    if user:
        if scope != FULL and not reads_only(request):
            raise HTTPException(status.HTTP_403_FORBIDDEN, READ_ONLY_TOKEN)
        _scope(request)[TOKEN_SCOPE] = scope
        return user
    user = await _internal_owner(request, db)
    if user:
        return user
    if unavailable:
        raise session_store.StoreUnavailable()
    headers = {"set-cookie": _clearing_cookie_header(request)} if _presented(request) else {}
    if request.url.path.rstrip("/") == MCP_PATH:
        headers["www-authenticate"] = mcp_challenge(request)
        if not _presented(request):
            headers["access-control-allow-origin"] = "*"
            headers["access-control-expose-headers"] = "WWW-Authenticate"
            headers["vary"] = "Origin, Authorization"
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, SIGN_IN_REQUIRED, headers=headers or None)


async def current_user_detached(request: Request) -> User:
    async with ReadSessionLocal() as db:
        return await current_user(request, db)


async def session_owner(request: Request, db: Db) -> User:
    user, unavailable = await _session_user(request, db)
    if user:
        return user
    if unavailable:
        raise session_store.StoreUnavailable()
    raise HTTPException(status.HTTP_403_FORBIDDEN, SESSION_ONLY)


Owner = Annotated[User, Depends(current_user)]
SessionOwner = Annotated[User, Depends(session_owner)]


async def confirm_password(
    request: Request, db: Db, user: User, password: str, field: str = "password", wrong: str = WRONG_PASSWORD
) -> None:
    stored = user.password_hash
    attempt = await throttle.admit(request, user.email)
    password = password if len(password) <= MAX_PASSWORD_LENGTH else ""
    if not password or not await verify_password_bounded(stored, password):
        await throttle.failed(attempt, db)
        raise FieldErrors({field: wrong})
    await throttle.passed(attempt)


async def setup_status(db: Db) -> SetupStatus:
    initialized = await queries.user_exists(db, OWNER_ID)
    code = None if initialized else await setup_code_hash(db)
    return SetupStatus(initialized=bool(initialized), code_required=code is not None)


async def setup(body: SetupRequest, request: Request, response: Response, db: Db) -> UserOut:
    from ..accounts.accounts_paper import ensure_paper_account
    from ..accounts.accounts_sessions import account_changed

    expected = await setup_code_hash(db)
    if expected is not None:
        attempt = await throttle.admit(request, everyone=True)
        if not hmac.compare_digest(hash_token(normal_setup_code(body.setup_code or "")), expected):
            await throttle.failed(attempt, db)
            raise FieldErrors({"setup_code": WRONG_SETUP_CODE})
        await throttle.passed(attempt)
    password_hash = await hash_password_bounded(body.password)
    now = utcnow()
    user = User(id=OWNER_ID, email=body.email, password_hash=password_hash, created_at=now, updated_at=now)
    queries.add_user(db, user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_SET_UP) from None
    await queries.delete_setting(db, SETUP_CODE_KEY)
    token = await start_session(request, user.id)
    paper = await ensure_paper_account(request, db)
    await db.commit()
    if paper is not None:
        await account_changed(request, paper.id)
    _set_session_cookie(response, token, request)
    return _public(user)


async def login(body: LoginRequest, request: Request, response: Response, db: Db) -> LoginOut:
    email = body.email.strip().lower()
    async with read_session(db) as reader:
        user = await queries.user_by_email(reader, email)
    stored = user.password_hash if user else await _dummy_hash()
    attempt = await throttle.admit(request, email[:320])
    password = body.password if len(body.password) <= MAX_PASSWORD_LENGTH else ""
    valid = await verify_password_bounded(stored, password)
    if not user or not valid or not password:
        await throttle.failed(attempt, db)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)
    user = await queries.user_by_id(db, user.id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password_bounded(password)
        user.updated_at = utcnow()
    if user.totp_secret:
        await throttle.passed(attempt)
        challenge = await session_store.new_challenge(request, user.id)
        await db.commit()
        return LoginOut(**_public(user).model_dump(), two_factor_required=True, challenge=challenge)
    await throttle.signed_in(attempt)
    token = await start_session(request, user.id)
    await db.commit()
    _set_session_cookie(response, token, request)
    return LoginOut(**_public(user).model_dump())


async def logout(request: Request, db: Db) -> Response:
    for token, _ in _presented(request):
        try:
            await session_store.revoke_token(request, token)
        except session_store.StoreUnavailable:
            log.warning("Couldn't end a session in Redis on sign-out; its cookie is cleared")
    await db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, request)
    return response


async def me(user: Owner) -> UserOut:
    return _public(user)


async def change_password(body: PasswordChange, request: Request, user: Owner, db: Db) -> Response:
    user_id = user.id
    await db.commit()
    await confirm_password(
        request, db, user, body.current_password, "current_password", "The current password is incorrect."
    )
    if body.new_password == body.current_password:
        raise FieldErrors({"new_password": "Use a password different from the current one."})
    password_hash = await hash_password_bounded(body.new_password)
    row = await queries.user_by_id(db, user_id)
    if row is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, SIGN_IN_REQUIRED)
    row.password_hash = password_hash
    row.updated_at = utcnow()
    revoked = len(list(await token_queries.token_ids_of(db, user_id))) if body.revoke_tokens else 0
    if revoked:
        await token_queries.delete_tokens_of(db, user_id)
    kept = "" if body.revoke_tokens else " API tokens were kept, as you chose."
    await post_update(
        db,
        level="warning",
        category="security",
        title="Password changed",
        message=(
            "Other browsers were signed out."
            + (f" {revoked} API token{'s' if revoked != 1 else ''} revoked." if revoked else kept)
        ),
    )
    await session_store.revoke_others(request, user_id, current_session_key(request))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
