import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache

from fastapi import HTTPException, Request, status
from redis.exceptions import RedisError

from ..config.settings import settings
from ..services.access.security import new_session_token
from .session import utcnow

SESSION_PREFIX = "auth:session:"
USER_PREFIX = "auth:sessions:"
CHALLENGE_PREFIX = "auth:2fa:challenge:"
CODE_FAILS_PREFIX = "auth:2fa:fails:"
RECOVERY_USED_PREFIX = "auth:2fa:recovery-used:"
TOUCH_SECONDS = 60
CHALLENGE_SECONDS = 300
CHALLENGE_TRIES = 5
CODE_FAILS_LIMIT = 10
CODE_FAILS_SECONDS = 900
RECOVERY_USED_SECONDS = 600
MAX_USER_AGENT = 400
PUBLIC_ID_LENGTH = 16
NO_REDIS = "Sign-in is unavailable because the backend can't reach Redis. Start Redis and try again."

log = logging.getLogger("volrix.auth")


class StoreUnavailable(HTTPException):
    def __init__(self) -> None:
        super().__init__(status.HTTP_503_SERVICE_UNAVAILABLE, NO_REDIS)


@dataclass(frozen=True)
class Session:
    key: str
    user_id: int
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str
    user_agent: str
    two_factor: bool
    host_cookie: bool = False

    @property
    def public_id(self) -> str:
        return self.key[:PUBLIC_ID_LENGTH]


@cache
def _pepper() -> bytes:
    return hashlib.sha256(b"volrix-session\0" + (settings.encryption_key or "").encode()).digest()


def session_key(token: str) -> str:
    return hmac.new(_pepper(), token.encode(), hashlib.sha256).hexdigest()


def redis_of(request: Request):
    client = getattr(request.app.state, "redis", None)
    if client is None:
        raise StoreUnavailable()
    return client


def _text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value.decode() if isinstance(value, bytes) else value


def _parse(key: str, raw: dict) -> Session | None:
    data = {_text(name): _text(value) for name, value in raw.items()}
    try:
        return Session(
            key=key,
            user_id=int(data["user_id"]),
            created_at=datetime.fromisoformat(data["created_at"]),
            last_seen_at=datetime.fromisoformat(data["last_seen_at"]),
            expires_at=datetime.fromisoformat(data["expires_at"]),
            ip=data.get("ip", ""),
            user_agent=data.get("user_agent", ""),
            two_factor=data.get("two_factor") == "1",
            host_cookie=data.get("host_cookie") == "1",
        )
    except (KeyError, ValueError):
        return None


async def _guard(call):
    try:
        return await call
    except RedisError:
        log.warning("Redis failed during a sign-in session call", exc_info=True)
        raise StoreUnavailable() from None


async def create(
    request: Request, user_id: int, *, ip: str, user_agent: str, two_factor: bool, host_cookie: bool = False
) -> str:
    redis = redis_of(request)
    token = new_session_token()
    key = session_key(token)
    now = utcnow()
    expires = now + timedelta(hours=settings.session_ttl_hours)
    mapping = {
        "user_id": str(user_id),
        "created_at": now.isoformat(),
        "last_seen_at": now.isoformat(),
        "expires_at": expires.isoformat(),
        "ip": ip[:64],
        "user_agent": user_agent[:MAX_USER_AGENT],
        "two_factor": "1" if two_factor else "0",
        "host_cookie": "1" if host_cookie else "0",
    }

    async def write():
        alive = await _prune(redis, user_id)
        index_expires = max([session.expires_at for session in alive] + [expires])
        async with redis.pipeline(transaction=True) as pipe:
            pipe.hset(SESSION_PREFIX + key, mapping=mapping)
            pipe.expireat(SESSION_PREFIX + key, expires)
            pipe.sadd(USER_PREFIX + str(user_id), key)
            pipe.expireat(USER_PREFIX + str(user_id), index_expires)
            await pipe.execute()

    await _guard(write())
    return token


async def find(request: Request, token: str) -> Session | None:
    redis = redis_of(request)
    key = session_key(token)
    raw = await _guard(redis.hgetall(SESSION_PREFIX + key))
    session = _parse(key, raw) if raw else None
    if session is None or session.expires_at <= utcnow():
        return None
    if (utcnow() - session.last_seen_at).total_seconds() > TOUCH_SECONDS:
        try:
            await _update(redis, session, "last_seen_at", utcnow().isoformat())
        except RedisError:
            log.info("Skipped recording a session's last use: Redis didn't answer")
    return session


async def _update(redis, session: Session, field: str, value: str) -> None:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.hset(SESSION_PREFIX + session.key, field, value)
        pipe.expireat(SESSION_PREFIX + session.key, session.expires_at)
        await pipe.execute()


async def mark_two_factor(request: Request, key: str) -> None:
    redis = redis_of(request)

    async def write():
        raw = await redis.hgetall(SESSION_PREFIX + key)
        session = _parse(key, raw) if raw else None
        if session is not None:
            await _update(redis, session, "two_factor", "1")

    await _guard(write())


async def _prune(redis, user_id: int) -> list[Session]:
    index = USER_PREFIX + str(user_id)
    keys = sorted(_text(key) for key in await redis.smembers(index))
    if not keys:
        return []
    async with redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.hgetall(SESSION_PREFIX + key)
        rows = await pipe.execute()
    now = utcnow()
    alive: list[Session] = []
    dead: list[str] = []
    for key, raw in zip(keys, rows, strict=True):
        session = _parse(key, raw) if raw else None
        if session is None or session.expires_at <= now:
            dead.append(key)
        else:
            alive.append(session)
    if dead:
        await redis.srem(index, *dead)
    return alive


async def list_for(request: Request, user_id: int) -> list[Session]:
    return await _guard(_prune(redis_of(request), user_id))


async def revoke(request: Request, user_id: int, keys: list[str]) -> None:
    if not keys:
        return
    redis = redis_of(request)

    async def write():
        async with redis.pipeline(transaction=True) as pipe:
            pipe.delete(*(SESSION_PREFIX + key for key in keys))
            pipe.srem(USER_PREFIX + str(user_id), *keys)
            await pipe.execute()

    await _guard(write())


async def revoke_token(request: Request, token: str) -> None:
    redis = redis_of(request)
    key = session_key(token)
    raw = await _guard(redis.hgetall(SESSION_PREFIX + key))
    session = _parse(key, raw) if raw else None
    if session is None:
        await _guard(redis.delete(SESSION_PREFIX + key))
        return
    await revoke(request, session.user_id, [key])


async def revoke_others(request: Request, user_id: int, keep: str | None) -> int:
    sessions = await list_for(request, user_id)
    keys = [session.key for session in sessions if session.key != keep]
    await revoke(request, user_id, keys)
    return len(keys)


async def new_challenge(request: Request, user_id: int) -> str:
    redis = redis_of(request)
    challenge = new_session_token()
    name = CHALLENGE_PREFIX + session_key(challenge)

    async def write():
        async with redis.pipeline(transaction=True) as pipe:
            pipe.hset(name, mapping={"user_id": str(user_id), "tries": "0"})
            pipe.expire(name, CHALLENGE_SECONDS)
            await pipe.execute()

    await _guard(write())
    return challenge


async def claim_attempt(request: Request, challenge: str) -> tuple[int, int] | None:
    redis = redis_of(request)
    name = CHALLENGE_PREFIX + session_key(challenge)

    async def run():
        if await redis.hget(name, "user_id") is None:
            return None
        async with redis.pipeline(transaction=True) as pipe:
            pipe.hincrby(name, "tries", 1)
            pipe.hget(name, "user_id")
            pipe.ttl(name)
            tries, user_id, ttl = await pipe.execute()
        if ttl < 0 or user_id is None or tries > CHALLENGE_TRIES:
            await redis.delete(name)
            return None
        try:
            return int(_text(user_id)), CHALLENGE_TRIES - tries
        except ValueError:
            await redis.delete(name)
            return None

    return await _guard(run())


async def end_challenge(request: Request, challenge: str) -> None:
    await _guard(redis_of(request).delete(CHALLENGE_PREFIX + session_key(challenge)))


async def count_code_attempt(request: Request, user_id: int) -> tuple[int, int]:
    redis = redis_of(request)
    name = CODE_FAILS_PREFIX + str(user_id)

    async def run():
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(name, "0", nx=True, ex=CODE_FAILS_SECONDS)
            pipe.incr(name)
            pipe.ttl(name)
            _, count, ttl = await pipe.execute()
        if ttl < 0:
            await redis.expire(name, CODE_FAILS_SECONDS)
            ttl = CODE_FAILS_SECONDS
        return int(count), max(1, int(ttl))

    return await _guard(run())


async def uncount_code_attempt(request: Request, user_id: int) -> None:
    await _guard(redis_of(request).incr(CODE_FAILS_PREFIX + str(user_id), -1))


async def clear_code_failures(request: Request, user_id: int) -> None:
    await _guard(redis_of(request).delete(CODE_FAILS_PREFIX + str(user_id)))


async def claim_recovery_code(request: Request, user_id: int, digest: str) -> bool:
    redis = redis_of(request)
    name = f"{RECOVERY_USED_PREFIX}{user_id}:{digest}"
    return bool(await _guard(redis.set(name, "1", nx=True, ex=RECOVERY_USED_SECONDS)))
