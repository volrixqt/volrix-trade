from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import nats.errors
from sqlalchemy.exc import OperationalError

from core.messaging.messaging import decode, fetch_ready, pending_after
from core.security import signing

from ..database.session import SessionLocal

log = logging.getLogger("volrix.events")

BATCH = 50
WAIT = 5.0
MAX_HOLD = 0.25

Effect = Callable[[], Awaitable[None]]
Handle = Callable[[Any, dict[str, Any]], Awaitable[Effect | None]]


async def consume(
    subscription,
    handle: Handle,
    what: str,
    *,
    retry: tuple[type[BaseException], ...],
    retry_delay: float,
    signed: bool,
) -> None:
    pending = 0
    while True:
        try:
            messages = await fetch_ready(subscription, BATCH, WAIT, pending=pending)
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
        await store(messages, handle, what, retry=retry, retry_delay=retry_delay, signed=signed)


async def _finish(done: list, again: list, effects: list[Effect], what: str, retry_delay: float) -> None:
    for effect in effects:
        try:
            await effect()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("A post-commit step for a %s event failed", what, exc_info=True)
    for message in again:
        await message.nak(delay=retry_delay)
    for message in done:
        await message.ack()


async def store(
    messages: list,
    handle: Handle,
    what: str,
    *,
    retry: tuple[type[BaseException], ...],
    retry_delay: float,
    signed: bool,
) -> None:
    accepted = []
    for message in messages:
        if signed and not signing.accepted_or_older(message, f"{what} event"):
            log.warning("Ignored an unsigned %s event on %s", what, message.subject)
            await message.ack()
            continue
        accepted.append(message)
    remaining = accepted
    while remaining:
        try:
            done, again, effects, remaining = await _together(remaining, handle, what, retry)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(
                "Couldn't store %d %s event(s) in one transaction (%s); storing them one by one",
                len(remaining),
                what,
                type(exc).__name__,
            )
            await _one_by_one(remaining, handle, what, retry, retry_delay)
            return
        await _finish(done, again, effects, what, retry_delay)


async def _together(
    messages: list, handle: Handle, what: str, retry: tuple
) -> tuple[list, list, list[Effect], list]:
    done, again, effects = [], [], []
    taken = 0
    async with SessionLocal() as db:
        await db.connection()
        started = time.monotonic()
        for message in messages:
            taken += 1
            effect: Effect | None = None
            try:
                async with db.begin_nested():
                    effect = await handle(db, decode(message.data))
            except OperationalError:
                raise
            except retry as exc:
                log.warning("A %s event can't be stored yet (%s); trying again shortly", what, exc)
                again.append(message)
                if taken < len(messages) and time.monotonic() - started >= MAX_HOLD:
                    break
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Couldn't store a %s event; skipping it", what)
                effect = None
            if callable(effect):
                effects.append(effect)
            done.append(message)
            if taken < len(messages) and time.monotonic() - started >= MAX_HOLD:
                break
        await db.commit()
    return done, again, effects, messages[taken:]


async def _one_by_one(
    messages: list, handle: Handle, what: str, retry: tuple, retry_delay: float
) -> None:
    for message in messages:
        effect: Effect | None = None
        try:
            async with SessionLocal() as db:
                effect = await handle(db, decode(message.data))
                await db.commit()
        except retry as exc:
            log.warning("A %s event can't be stored yet (%s); trying again shortly", what, exc)
            await message.nak(delay=retry_delay)
            continue
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't store a %s event; skipping it", what)
            effect = None
        await _finish([message], [], [effect] if callable(effect) else [], what, retry_delay)
