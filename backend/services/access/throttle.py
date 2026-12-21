from __future__ import annotations

import math
from dataclasses import dataclass, field

from fastapi import HTTPException, Request, status
from redis.exceptions import RedisError

from ...database import session_store
from ...database import throttle as queries
from ...database.session import Db
from ...models import OWNER_ID
from ..updates import post_update
from .client import came_through_proxy, client_address

FREE_PER_ADDRESS = 5
FREE_PER_ACCOUNT = 10
FREE_OVERALL = 50
FIRST_DELAY = 30
MAX_DELAY = 900
FORGET_AFTER = 3600
ALERT_EVERY = 3600
EVERYONE = "all"


class TooMany(Exception):
    def __init__(self, seconds: int):
        super().__init__(seconds)
        self.seconds = max(1, seconds)


@dataclass
class Attempt:
    request: Request
    address: str
    counted: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    repeats: int = 0


def delay(count: int, free: int) -> int:
    if count < free:
        return 0
    return min(MAX_DELAY, FIRST_DELAY * 2 ** min(count - free, 10))


def wait_text(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def refusal(seconds: int, what: str = "failed sign-ins") -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        f"Too many {what}. Try again in {wait_text(seconds)}.",
        headers={"Retry-After": str(seconds)},
    )


def address_bucket(address: str) -> str:
    return f"ip:{address}"


def account_bucket(account: str) -> str:
    return f"account:{session_store.session_key('throttle:' + account)[:32]}"


async def trusted(request: Request, address: str) -> bool:
    if not came_through_proxy(request):
        return True
    sessions = await session_store.list_for(request, OWNER_ID)
    return any(session.ip == address for session in sessions)


async def _take(redis, attempt: Attempt, bucket: str, free: int) -> None:
    count = await queries.count(redis, bucket, FORGET_AFTER)
    wait = delay(count, free)
    if wait and not await queries.hold(redis, bucket, wait):
        await queries.uncount(redis, bucket, FORGET_AFTER)
        raise TooMany(await queries.held_for(redis, bucket))
    attempt.counted.append(bucket)
    if wait:
        attempt.held.append(bucket)
        attempt.repeats = max(attempt.repeats, count)


async def _refund(redis, attempt: Attempt) -> None:
    for bucket in attempt.held:
        await queries.release(redis, bucket)
    for bucket in attempt.counted:
        await queries.uncount(redis, bucket, FORGET_AFTER)
    attempt.counted, attempt.held = [], []


async def admit(request: Request, account: str | None = None, *, everyone: bool = False) -> Attempt:
    redis = session_store.redis_of(request)
    attempt = Attempt(request, client_address(request))
    shared = []
    if account is not None:
        shared.append((account_bucket(account), FREE_PER_ACCOUNT))
    if everyone or account is not None:
        shared.append((EVERYONE, FREE_OVERALL))
    try:
        try:
            await _take(redis, attempt, address_bucket(attempt.address), FREE_PER_ADDRESS)
            for bucket, free in shared:
                try:
                    await _take(redis, attempt, bucket, free)
                except TooMany:
                    if not await trusted(request, attempt.address):
                        raise
        except TooMany as exc:
            await _refund(redis, attempt)
            raise refusal(exc.seconds) from None
    except RedisError:
        raise session_store.StoreUnavailable() from None
    return attempt


async def passed(attempt: Attempt) -> None:
    try:
        await _refund(session_store.redis_of(attempt.request), attempt)
    except RedisError:
        raise session_store.StoreUnavailable() from None


async def signed_in(attempt: Attempt) -> None:
    await passed(attempt)
    try:
        await queries.forget(session_store.redis_of(attempt.request), address_bucket(attempt.address))
    except RedisError:
        raise session_store.StoreUnavailable() from None


async def clear_address(request: Request) -> None:
    try:
        await queries.forget(session_store.redis_of(request), address_bucket(client_address(request)))
    except RedisError:
        raise session_store.StoreUnavailable() from None


async def failed(attempt: Attempt, db: Db) -> None:
    if not attempt.held:
        return
    await post_update(
        db,
        level="warning",
        category="security",
        title="Repeated failed sign-ins",
        message=(
            f"{attempt.repeats} wrong passwords or codes in a row, the latest from {attempt.address}. "
            f"Each further try from there now waits, up to {MAX_DELAY // 60} minutes. If this wasn't you, "
            "use a long password that you use nowhere else and turn on two-factor sign-in in "
            "Settings > Account."
        ),
        dedupe_key="sign-in:failures",
        cooldown=ALERT_EVERY,
    )
    await db.commit()
