import asyncio
import hmac
import re
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS, BrokerError, Session, SessionExpired
from brokers.arrow.client import redirect_checksum

from ...database import accounts as queries
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import BrokerAccount, BrokerLoginState
from ...schemas.accounts import (
    AccountOut,
    CodeChallengeOut,
    CodeLoginFinish,
    CodeLoginSend,
    CodeLoginStart,
    LoginCallback,
    LoginPaste,
    LoginUrl,
)
from ...schemas.envelope import Envelope, ok
from ..instruments.refresh import refresh_after_login
from ..updates import post_update
from .accounts import _guard_change
from .accounts_clients import AppSource, app_of, broker_client, login_lock, redirect_url, vault
from .accounts_credentials import _ensure_not_duplicate
from .accounts_out import account_out
from .accounts_schedule import ist_clock
from .accounts_sessions import (
    account_changed,
    clear_session,
    code_login,
    expire_session,
    get_account,
    login_method,
    redirect_login,
    require_session,
    session_secret,
    stored_session,
)
from .static_ips import account_route, note_route_success

LOGIN_STATE_TTL = timedelta(minutes=10)
STATELESS_LOGIN_TTL = timedelta(minutes=5)
LOGIN_RUNNING = "A login for this account is already running."


def _claim(source: AppSource, account_id: int) -> asyncio.Lock:
    lock = login_lock(source, account_id)
    if lock.locked():
        raise HTTPException(status.HTTP_409_CONFLICT, LOGIN_RUNNING)
    return lock


def _arrow_proof(credentials: dict[str, str], params: dict[str, str]) -> bool:
    token, checksum = params.get("request-token"), params.get("checksum")
    if not token or not checksum:
        return False
    try:
        expected = redirect_checksum(credentials, token)
    except KeyError:
        return False
    return hmac.compare_digest(expected, checksum.strip().lower())


REDIRECT_PROOFS = {"arrow": _arrow_proof}


async def _save_login(request: AppSource, db: AsyncSession, account_id: int, call) -> AccountOut:
    try:
        session: Session = await call
    except BrokerError as exc:
        account = await get_account(db, account_id)
        account.last_error = exc.message
        account.updated_at = utcnow()
        await db.commit()
        raise
    account = await get_account(db, account_id)
    if session.client_id:
        credentials = vault(request).decrypt(account.credentials)
        try:
            await _ensure_not_duplicate(
                request, db, account.broker, credentials, account.id, session.client_id
            )
        except FieldErrors as exc:
            message = next(iter(exc.fields.values()))
            account.last_error = f"{message} Delete one of the two accounts."
            await db.commit()
            raise BrokerError(account.last_error, status=409) from None
    now = utcnow()
    account.session = session_secret(request, session)
    account.session_expires_at = session.expires_at
    account.broker_client_id = session.client_id or account.broker_client_id
    account.broker_user_name = session.user_name or account.broker_user_name
    account.last_login_at = now
    account.last_error = session.notice
    account.updated_at = now
    if session.notice:
        await post_update(
            db,
            level="warning",
            category="login",
            title=f"{account.label}: logged in with a warning",
            message=session.notice,
            account_id=account_id,
            dedupe_key=f"login:{account_id}:notice",
            cooldown=3600,
        )
    await db.commit()
    await note_route_success(account.static_ip_id)
    await account_changed(request, account_id)
    await refresh_after_login(getattr(app_of(request).state, "instruments", None), db, account.broker)
    if db.in_transaction():
        await db.commit()
    return await account_out(request, account, db)


def require_redirect_login(broker: str) -> None:
    spec = BROKERS[broker].spec
    if not spec.redirect_login:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{spec.name} has no browser login. Use Log in automatically: Volrix logs in through "
            f"{spec.name}'s API with the details saved on this account.",
        )


def require_account_redirect(account: BrokerAccount) -> None:
    require_redirect_login(account.broker)
    method = login_method(account)
    if method and not method.redirect_login:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"This account logs in with {method.name}, which has no browser login. Log in with a code from "
            "the account's page instead.",
        )


async def start_manual_login(account_id: int, request: Request, db: Db) -> Envelope[LoginUrl]:
    account = await get_account(db, account_id)
    require_account_redirect(account)
    credentials = vault(request).decrypt(account.credentials)
    now = utcnow()
    state = secrets.token_urlsafe(24)
    lasts = LOGIN_STATE_TTL if BROKERS[account.broker].spec.echoes_state else STATELESS_LOGIN_TTL
    await queries.delete_login_states_until(db, now)
    queries.add_login_state(db, BrokerLoginState(state=state, account_id=account.id, expires_at=now + lasts))
    url = broker_client(request, account.broker).login_url(credentials, state, redirect_url(account.broker))
    await db.commit()
    return ok(LoginUrl(url=url))


async def _proven_pending(
    request: Request, db: AsyncSession, broker: str, params: dict[str, str]
) -> BrokerLoginState | None:
    rows = (await queries.pending_login_states(db, broker, utcnow())).all()
    waiting = {row.account_id: row for row in rows}
    if len(waiting) <= 1:
        return rows[0] if rows else None
    proof = REDIRECT_PROOFS.get(broker)
    proven = []
    for account_id, row in waiting.items():
        account = await queries.account_by_id(db, account_id)
        if (
            proof is not None
            and account is not None
            and proof(vault(request).decrypt(account.credentials), params)
        ):
            proven.append(row)
    if len(proven) == 1:
        return proven[0]
    name = BROKERS[broker].spec.name
    raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        f"More than one {name} login is waiting, so Volrix can't tell which account this one is for. "
        "Copy this page's address and paste it on the account's page.",
    )


async def finish_manual_login(body: LoginCallback, request: Request, db: Db) -> Envelope[AccountOut]:
    if body.broker in BROKERS:
        require_redirect_login(body.broker)
    state = body.params.get("state") or body.params.get("State") or ""
    stateless = not state and body.broker in BROKERS and not BROKERS[body.broker].spec.echoes_state
    if stateless:
        pending = await _proven_pending(request, db, body.broker, body.params)
    else:
        pending = await queries.login_state(db, state) if state else None
    if not pending or pending.expires_at <= utcnow():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This login link has expired or was already used. Start the login again from the account page.",
        )
    account = await get_account(db, pending.account_id)
    if account.broker != body.broker:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This login came back from a different broker.")
    require_account_redirect(account)
    async with _claim(request, account.id):
        if stateless:
            await queries.delete_login_states_of(db, account.id)
        else:
            await queries.remove_login_state(db, pending)
        credentials = vault(request).decrypt(account.credentials)
        route = await account_route(request, db, account)
        account_id = account.id
        await db.commit()
        call = broker_client(request, account.broker, route).complete_login(
            credentials, body.params, redirect_url=redirect_url(account.broker)
        )
        return ok(await _save_login(request, db, account_id, call))


LOGIN_TOKEN_PARAM = {
    "kite": "request_token",
    "fivepaisa": "RequestToken",
    "fyers": "auth_code",
    "angelone": "auth_token",
    "pocketful": "code",
    "upstox": "code",
    "arrow": "request-token",
}


def _pasted_params(broker: str, text: str) -> dict[str, str]:
    text = text.strip()
    query = urlsplit(text).query if "://" in text or text.startswith("/") else text.lstrip("?")
    params = {key: values[-1] for key, values in parse_qs(query).items()}
    if not params and re.fullmatch(r"[A-Za-z0-9_-]{8,256}", text):
        params = {LOGIN_TOKEN_PARAM.get(broker, "request_token"): text}
    return params


async def finish_pasted_login(
    account_id: int, body: LoginPaste, request: Request, db: Db
) -> Envelope[AccountOut]:
    async with _claim(request, account_id):
        account = await get_account(db, account_id)
        require_account_redirect(account)
        params = _pasted_params(account.broker, body.url)
        if not any(params.get(key) for key in set(LOGIN_TOKEN_PARAM.values())):
            raise FieldErrors(
                {"url": "Paste the full address the broker sent you to; it contains the request token."}
            )
        state = params.get("state") or params.get("State")
        if not await queries.waiting_login_state(db, account_id, utcnow(), state):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "This login has expired or belongs to another attempt. Start the login again, then paste the new address.",
            )
        await queries.delete_login_states_of(db, account_id)
        credentials = vault(request).decrypt(account.credentials)
        broker = broker_client(request, account.broker, await account_route(request, db, account))
        await db.commit()
        call = broker.complete_login(credentials, params, redirect_url=redirect_url(account.broker))
        return ok(await _save_login(request, db, account_id, call))


async def _code_account(account_id: int, request: Request, db: AsyncSession) -> tuple[Any, dict[str, str]]:
    account = await get_account(db, account_id)
    if not code_login(account):
        raise HTTPException(status.HTTP_409_CONFLICT, "This account doesn't log in with a code.")
    credentials = vault(request).decrypt(account.credentials)
    broker = broker_client(request, account.broker, await account_route(request, db, account))
    await db.commit()
    return broker, credentials


async def start_code_login(
    account_id: int, body: CodeLoginStart, request: Request, db: Db
) -> Envelope[CodeChallengeOut]:
    broker, credentials = await _code_account(account_id, request, db)
    password = body.password.strip() or credentials.get("password")
    if not password:
        raise FieldErrors({"password": "Enter your password."})
    challenge = await broker.start_code_login({**credentials, "password": password})
    return ok(CodeChallengeOut.model_validate(challenge, from_attributes=True))


async def send_login_code(account_id: int, body: CodeLoginSend, request: Request, db: Db) -> Envelope[None]:
    broker, credentials = await _code_account(account_id, request, db)
    await broker.send_login_code(credentials, body.request_id)
    return ok(None)


async def finish_code_login(
    account_id: int, body: CodeLoginFinish, request: Request, db: Db
) -> Envelope[AccountOut]:
    code = "".join(body.code.split())
    if not code:
        raise FieldErrors({"code": "Enter the verification code."})
    async with _claim(request, account_id):
        broker, credentials = await _code_account(account_id, request, db)
        call = broker.finish_code_login(credentials, body.request_id, body.method, code)
        return ok(await _save_login(request, db, account_id, call))


async def run_auto_login(source: AppSource, db: AsyncSession, account_id: int) -> AccountOut:
    account = await get_account(db, account_id)
    if not account.auto_login_enabled and (redirect_login(account) or code_login(account)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Turn on automatic login for this account first.")
    credentials = vault(source).decrypt(account.credentials)
    broker = broker_client(source, account.broker, await account_route(source, db, account))
    await db.commit()
    call = broker.auto_login(credentials, redirect_url=redirect_url(account.broker))
    return await _save_login(source, db, account_id, call)


async def run_renewal(source: AppSource, db: AsyncSession, account_id: int) -> AccountOut:
    account = await get_account(db, account_id)
    session = require_session(source, account)
    credentials = vault(source).decrypt(account.credentials)
    broker = broker_client(source, account.broker, await account_route(source, db, account))
    await db.commit()
    return await _save_login(source, db, account_id, broker.renew_session(credentials, session))


async def auto_login(account_id: int, request: Request, db: Db) -> Envelope[AccountOut]:
    async with _claim(request, account_id):
        try:
            result = await run_auto_login(request, db, account_id)
        except BrokerError as exc:
            account = await get_account(db, account_id)
            await post_update(
                db,
                level="warning",
                category="login",
                title=f"{account.label}: automatic login failed",
                message=exc.message,
                account_id=account_id,
            )
            await db.commit()
            raise
        await post_update(
            db,
            level="info",
            category="login",
            title=f"{result.label}: logged in",
            message=(
                f"Automatic login to {result.broker_name} succeeded. "
                f"The session lasts until {ist_clock(result.session.expires_at)}."
            ),
            account_id=account_id,
        )
        await db.commit()
        return ok(result)


async def check_session(account_id: int, request: Request, db: Db) -> Envelope[AccountOut]:
    account = await get_account(db, account_id)
    session = stored_session(request, account)
    if not session:
        return ok(await account_out(request, account, db))
    credentials = vault(request).decrypt(account.credentials)
    broker = broker_client(request, account.broker, await account_route(request, db, account))
    await db.commit()
    try:
        profile = await broker.verify(credentials, session)
    except SessionExpired as exc:
        account = await expire_session(request, db, account_id, exc.message)
        return ok(await account_out(request, account, db))
    account = await get_account(db, account_id)
    account.broker_client_id = profile.get("client_id") or account.broker_client_id
    account.broker_user_name = profile.get("user_name") or account.broker_user_name
    account.last_error = profile.get("notice")
    await db.commit()
    return ok(await account_out(request, account, db))


async def logout_broker(
    account_id: int, request: Request, db: Db, force: bool = False
) -> Envelope[AccountOut]:
    account = await get_account(db, account_id)
    spec = BROKERS[account.broker].spec
    if spec.simulated:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{spec.name} accounts are always logged in.")
    await _guard_change(db, account, ["logout"], force)
    clear_session(account)
    account.updated_at = utcnow()
    await db.commit()
    await account_changed(request, account_id)
    return ok(await account_out(request, account, db))
