import hmac
import logging
import secrets
from datetime import datetime

import pyotp
from fastapi import HTTPException, Request, Response, status
from redis.exceptions import RedisError

from ...database import session_store
from ...database import two_factor as queries
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import User
from ...schemas.auth import UserOut
from ...schemas.two_factor import (
    CodeIn,
    PasswordCodeIn,
    PasswordIn,
    RecoveryCodesOut,
    SetupOut,
    TwoFactorStatus,
    VerifyIn,
)
from ..updates import post_update
from . import throttle
from .auth import (
    SIGN_IN_REQUIRED,
    WRONG_PASSWORD,
    Owner,
    _public,
    _set_session_cookie,
    confirm_password,
    current_session_key,
    start_session,
)

log = logging.getLogger("volrix.auth")

ISSUER = "Volrix Trade"
PENDING_PREFIX = "auth:2fa:pending:"
USED_PREFIX = "auth:2fa:used:"
SETUP_SECONDS = 900
USED_SECONDS = 120
RECOVERY_COUNT = 10
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
MAX_CODE_LENGTH = 32

WRONG_CODE = "That code isn't right. Check the time on your phone and try the newest code."
USED_CODE = "That code was just used. Wait for the next one."
USED_RECOVERY_CODE = "That recovery code was already used."
SETUP_EXPIRED = "Setup expired. Start again and scan the new QR code."
CHALLENGE_EXPIRED = "This sign-in expired or had too many wrong codes. Enter your password again."
ALREADY_ON = "Two-factor sign-in is already on. Turn it off first to set up a new authenticator."
NOT_ON = "Two-factor sign-in is off."
CODE_NEEDED = "Enter the code from your authenticator app."


def _vault(request: Request):
    return request.app.state.vault


def _secret(request: Request, user: User) -> str | None:
    if not user.totp_secret:
        return None
    return _vault(request).decrypt(user.totp_secret)["secret"]


def _digits(code: str) -> str:
    return "".join(code.split())


def _recovery_form(code: str) -> str:
    return "".join(code.split()).replace("-", "").lower()


def new_recovery_codes() -> list[str]:
    codes = []
    for _ in range(RECOVERY_COUNT):
        letters = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{letters[:5]}-{letters[5:]}")
    return codes


def _digest(code: str) -> str:
    return session_store.session_key("recovery:" + _recovery_form(code))


def _hashes(codes: list[str]) -> list[str]:
    return [_digest(code) for code in codes]


def _status(user: User) -> TwoFactorStatus:
    return TwoFactorStatus(
        enabled=bool(user.totp_secret),
        enabled_at=user.totp_enabled_at if user.totp_secret else None,
        recovery_codes_left=len(user.recovery_codes or []) if user.totp_secret else 0,
    )


def matching_step(secret: str, code: str, at: datetime) -> int | None:
    if len(code) != 6 or not code.isdigit():
        return None
    totp = pyotp.TOTP(secret)
    step = totp.timecode(at)
    for offset in (0, -1, 1):
        if hmac.compare_digest(totp.generate_otp(step + offset), code):
            return step + offset
    return None


async def _fresh_step(request: Request, user_id: int, step: int) -> bool:
    redis = session_store.redis_of(request)
    try:
        return bool(await redis.set(f"{USED_PREFIX}{user_id}:{step}", "1", nx=True, ex=USED_SECONDS))
    except RedisError:
        raise session_store.StoreUnavailable() from None


async def check_code(request: Request, user: User, code: str, secret: str | None = None) -> str:
    if len(code) > MAX_CODE_LENGTH:
        raise FieldErrors({"code": WRONG_CODE})
    secret = secret or _secret(request, user)
    if secret is None:
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_ON)
    digits = _digits(code)
    step = matching_step(secret, digits, utcnow())
    if step is not None:
        if not await _fresh_step(request, user.id, step):
            raise FieldErrors({"code": USED_CODE})
        return "authenticator"
    if user.totp_secret and user.recovery_codes:
        wanted = _digest(code)
        for stored in user.recovery_codes:
            if hmac.compare_digest(stored, wanted):
                if not await session_store.claim_recovery_code(request, user.id, stored):
                    raise FieldErrors({"code": USED_RECOVERY_CODE})
                user.recovery_codes = [item for item in user.recovery_codes if item != stored]
                user.updated_at = utcnow()
                return "recovery"
    raise FieldErrors({"code": WRONG_CODE})


async def _check_password(request: Request, db: Db, user: User, password: str) -> None:
    await confirm_password(request, db, user, password, "password", WRONG_PASSWORD)


async def verify(request: Request, db: Db, user: User, code: str, secret: str | None = None) -> str:
    user_id = user.id
    attempt = await throttle.admit(request)
    count, left = await session_store.count_code_attempt(request, user_id)
    if count > session_store.CODE_FAILS_LIMIT and not await throttle.trusted(request, attempt.address):
        await throttle.passed(attempt)
        raise throttle.refusal(left, "wrong codes")
    try:
        method = await check_code(request, user, code, secret)
    except FieldErrors:
        await throttle.failed(attempt, db)
        if count == session_store.CODE_FAILS_LIMIT:
            await post_update(
                db,
                level="error",
                category="security",
                title="Too many wrong two-factor codes",
                message=(
                    f"{count} wrong codes in {session_store.CODE_FAILS_SECONDS // 60} minutes, so codes are "
                    "refused for a while. If this wasn't you, someone knows your password: change it in "
                    "Settings > Account."
                ),
            )
            await db.commit()
        raise
    except Exception:
        await session_store.uncount_code_attempt(request, user_id)
        await throttle.passed(attempt)
        raise
    if method == "recovery":
        await db.commit()
    await throttle.passed(attempt)
    await session_store.clear_code_failures(request, user_id)
    return method


async def confirm_owner(request: Request, db: Db, owner: User, password: str, code: str | None) -> User:
    user = await _owner_row(db, owner)
    await db.commit()
    await _check_password(request, db, user, password)
    if user.totp_secret:
        if not (code or "").strip():
            raise FieldErrors({"code": CODE_NEEDED})
        user = await _owner_row(db, owner)
        await verify(request, db, user, code)
    return user


async def _owner_row(db: Db, owner: User) -> User:
    row = await queries.user_by_id(db, owner.id)
    if row is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, SIGN_IN_REQUIRED)
    return row


async def two_factor_status(owner: Owner) -> TwoFactorStatus:
    return _status(owner)


async def start_setup(body: PasswordIn, request: Request, owner: Owner, db: Db) -> SetupOut:
    user = await _owner_row(db, owner)
    await db.commit()
    if user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON)
    await _check_password(request, db, user, body.password)
    secret = pyotp.random_base32()
    redis = session_store.redis_of(request)
    try:
        await redis.set(
            PENDING_PREFIX + str(user.id), _vault(request).encrypt({"secret": secret}), ex=SETUP_SECONDS
        )
    except RedisError:
        raise session_store.StoreUnavailable() from None
    url = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=ISSUER)
    return SetupOut(secret=secret, otpauth_url=url, expires_in=SETUP_SECONDS)


async def enable(body: CodeIn, request: Request, owner: Owner, db: Db) -> RecoveryCodesOut:
    user = await _owner_row(db, owner)
    if user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON)
    redis = session_store.redis_of(request)
    try:
        pending = await redis.get(PENDING_PREFIX + str(user.id))
    except RedisError:
        raise session_store.StoreUnavailable() from None
    if not pending:
        raise FieldErrors({"code": SETUP_EXPIRED})
    token = pending.decode() if isinstance(pending, bytes) else pending
    secret = _vault(request).decrypt(token)["secret"]
    await verify(request, db, user, body.code, secret)
    codes = new_recovery_codes()
    now = utcnow()
    user.totp_secret = _vault(request).encrypt({"secret": secret})
    user.totp_enabled_at = now
    user.recovery_codes = _hashes(codes)
    user.updated_at = now
    await post_update(
        db,
        level="warning",
        category="security",
        title="Two-factor sign-in turned on",
        message="Signing in now needs a code from your authenticator app. Other sessions were signed out.",
    )
    await db.commit()
    keep = current_session_key(request)
    try:
        await session_store.revoke_others(request, user.id, keep)
        if keep:
            await session_store.mark_two_factor(request, keep)
        await redis.delete(PENDING_PREFIX + str(user.id))
    except (session_store.StoreUnavailable, RedisError):
        log.warning("Two-factor sign-in is on, but Redis didn't answer when signing out the other sessions")
    return RecoveryCodesOut(recovery_codes=codes)


async def disable(body: PasswordCodeIn, request: Request, owner: Owner, db: Db) -> Response:
    user = await _owner_row(db, owner)
    if not user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_ON)
    await _check_password(request, db, user, body.password)
    await verify(request, db, user, body.code)
    user.totp_secret = None
    user.totp_enabled_at = None
    user.recovery_codes = None
    user.updated_at = utcnow()
    await post_update(
        db,
        level="warning",
        category="security",
        title="Two-factor sign-in turned off",
        message="Signing in needs only your password now.",
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def renew_recovery_codes(
    body: PasswordCodeIn, request: Request, owner: Owner, db: Db
) -> RecoveryCodesOut:
    user = await _owner_row(db, owner)
    if not user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_ON)
    await _check_password(request, db, user, body.password)
    await verify(request, db, user, body.code)
    codes = new_recovery_codes()
    user.recovery_codes = _hashes(codes)
    user.updated_at = utcnow()
    await post_update(
        db,
        level="info",
        category="security",
        title="New two-factor recovery codes",
        message="The old recovery codes no longer work.",
    )
    await db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


async def verify_login(body: VerifyIn, request: Request, response: Response, db: Db) -> UserOut:
    claim = await session_store.claim_attempt(request, body.challenge)
    user = await queries.user_by_id(db, claim[0]) if claim else None
    if user is None or not user.totp_secret:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, CHALLENGE_EXPIRED)
    try:
        method = await verify(request, db, user, body.code)
    except FieldErrors:
        if claim[1] <= 0:
            await session_store.end_challenge(request, body.challenge)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, CHALLENGE_EXPIRED) from None
        raise
    await session_store.end_challenge(request, body.challenge)
    await throttle.clear_address(request)
    token = await start_session(request, user.id, two_factor=True)
    if method == "recovery":
        left = len(user.recovery_codes or [])
        await post_update(
            db,
            level="warning",
            category="security",
            title="Signed in with a recovery code",
            message=f"{left} recovery code{'s' if left != 1 else ''} left. Make new ones in Settings if you're running low.",
        )
    await db.commit()
    _set_session_cookie(response, token, request)
    return _public(user)
