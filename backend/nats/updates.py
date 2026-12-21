from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

import nats.errors
from sqlalchemy.exc import OperationalError

from core.messaging.messaging import decode, encode, fetch_ready, pending_after
from core.security import signing

from ..config.settings import settings
from ..database.session import SessionLocal
from ..services.updates import cleanup, from_unsigned, post_from_event, safe_text
from . import batches

log = logging.getLogger("volrix.updates")

RETRY_DELAY = 10
UNSIGNED_LIMIT = 30
UNSIGNED_TOTAL = 120
TOTAL_KEY = ""
UNSIGNED_WINDOW = 60.0
PREFIX_PARTS = 3
MAX_PREFIXES = 1000


class Prepared:
    __slots__ = ("message", "data", "subject", "headers")

    def __init__(self, message, payload: dict[str, Any]) -> None:
        self.message = message
        self.data = encode(payload)
        self.subject = getattr(message, "subject", "")
        self.headers = getattr(message, "headers", None)

    async def ack(self) -> None:
        await self.message.ack()

    async def nak(self, delay: float | None = None) -> None:
        await self.message.nak(delay=delay)


class UnsignedLimit:
    def __init__(self, limit: int = UNSIGNED_LIMIT, window: float = UNSIGNED_WINDOW) -> None:
        self.limit = limit
        self.window = window
        self.seen: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float) -> bool:
        times = self.seen.get(key)
        if times is None:
            if len(self.seen) >= MAX_PREFIXES:
                self._prune(now)
            times = self.seen[key] = deque()
        while times and now - times[0] >= self.window:
            times.popleft()
        if len(times) >= self.limit:
            return False
        times.append(now)
        return True

    def _prune(self, now: float) -> None:
        for key in [key for key, times in self.seen.items() if not times or now - times[-1] >= self.window]:
            del self.seen[key]
        while len(self.seen) >= MAX_PREFIXES:
            del self.seen[next(iter(self.seen))]


unsigned_limit = UnsignedLimit()
unsigned_total = UnsignedLimit(limit=UNSIGNED_TOTAL)


def prefix(dedupe_key: Any) -> str:
    return ":".join(str(dedupe_key or "").split(":")[:PREFIX_PARTS])


def prepare(
    message, limit: UnsignedLimit | None = None, total: UnsignedLimit | None = None
) -> Prepared | None:
    payload = decode(message.data)
    if not payload:
        raise ValueError("an update must be a non-empty JSON object")
    if not signing.accepted_or_older(message, "update"):
        payload = from_unsigned(payload)
        now = time.monotonic()
        overall = total or unsigned_total
        if not overall.allow(TOTAL_KEY, now):
            return None
        if not (limit or unsigned_limit).allow(prefix(payload["dedupe_key"]), now):
            overall.seen[TOTAL_KEY].pop()
            return None
    return Prepared(message, safe_text(payload))


async def _post(db, payload: dict[str, Any]) -> None:
    await post_from_event(db, payload)


async def store_new(
    messages: list, limit: UnsignedLimit | None = None, total: UnsignedLimit | None = None
) -> None:
    ready, limited = [], 0
    for message in messages:
        try:
            item = prepare(message, limit, total)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't read an update; dropping it")
            await message.ack()
            continue
        if item is None:
            limited += 1
            await message.ack()
            continue
        ready.append(item)
    if limited:
        log.warning(
            "Dropped %d unsigned update(s) over the limit of %d a minute per source or %d in all",
            limited,
            UNSIGNED_LIMIT,
            UNSIGNED_TOTAL,
        )
    if ready:
        await batches.store(
            ready, _post, "update", retry=(OperationalError,), retry_delay=RETRY_DELAY, signed=False
        )


async def consume_new(subscription) -> None:
    log.info("Listening for updates.new")
    pending = 0
    while True:
        try:
            messages = await fetch_ready(subscription, batches.BATCH, batches.WAIT, pending=pending)
        except nats.errors.TimeoutError:
            pending = 0
            continue
        except asyncio.CancelledError:
            raise
        except Exception:
            pending = 0
            await asyncio.sleep(2)
            continue
        pending = pending_after(messages)
        try:
            await store_new(messages)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't store a batch of updates")


async def handle_new(message) -> None:
    await store_new([message])


async def handle_cleanup(message) -> None:
    async with SessionLocal() as db:
        removed = await cleanup(db)
        await db.commit()
    log.info("Removed %d update(s) older than %d days", removed, settings.updates_retention_days)
    await message.ack()
