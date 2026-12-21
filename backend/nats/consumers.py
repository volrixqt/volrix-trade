from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import nats.errors
from fastapi import FastAPI
from nats.js.api import AckPolicy, ConsumerConfig

from core.messaging.messaging import (
    AUTO_LOGIN,
    CALENDAR_SNAPSHOT,
    CALENDAR_SYNC,
    CANDLES_PERSIST,
    INSTRUMENTS_REFRESH,
    JOBS_STREAM,
    LOGIN_SCHEDULES,
    SCHEDULE_SETTINGS,
    STREAM_UNIVERSES_REFRESH,
    TRADES_BUILD,
    UPDATES_CLEANUP,
    UPDATES_NEW,
    UPDATES_STREAM,
    encode,
    ensure_jobs_stream,
    ensure_updates_stream,
    nats_url,
)
from core.security import signing

from ..database import calendar_store
from ..database.session import ReadSessionLocal
from ..services import schedules as schedules_module
from ..services.accounts import autologin
from ..services.calendar import expiries as calendar_expiries
from ..services.calendar import sync as calendar_sync
from ..services.history import service as history_service
from ..services.streams import universes as stream_universes
from . import performance
from . import position_check as position_check_module
from . import stream_live as stream_live_module
from . import updates as updates_module
from .connection import Messaging, _connect
from .handlers import MAX_DELIVERIES, RETRY_DELAY, handle_refresh

log = logging.getLogger("volrix.jobs")


@dataclass(frozen=True)
class Consumer:
    subject: str
    durable: str
    stream: str
    handle: Callable[[Any], Awaitable[None]]
    ack_wait: float
    max_deliver: int
    batch: int = 1
    concurrency: int = 1
    signed: bool = True
    drain: Callable[[Any], Awaitable[None]] | None = None


def consumers(app: FastAPI) -> list[Consumer]:
    return [
        Consumer(
            INSTRUMENTS_REFRESH,
            "backend-instruments",
            JOBS_STREAM,
            lambda message: handle_refresh(app.state.instruments, message),
            ack_wait=30 * 60,
            max_deliver=MAX_DELIVERIES,
        ),
        Consumer(
            AUTO_LOGIN,
            "backend-auto-login",
            JOBS_STREAM,
            lambda message: autologin.handle_job(app, message),
            ack_wait=10 * 60,
            max_deliver=autologin.ATTEMPTS + 2,
            batch=4,
            concurrency=4,
        ),
        Consumer(
            STREAM_UNIVERSES_REFRESH,
            "backend-stream-universes",
            JOBS_STREAM,
            lambda message: stream_universes.handle_job(app.state.universes, message),
            ack_wait=10 * 60,
            max_deliver=MAX_DELIVERIES,
        ),
        Consumer(
            CALENDAR_SYNC,
            "backend-calendar-sync",
            JOBS_STREAM,
            lambda message: calendar_sync.handle_job(app.state.calendar_sync, message),
            ack_wait=10 * 60,
            max_deliver=calendar_sync.MAX_DELIVERIES,
        ),
        Consumer(
            UPDATES_CLEANUP,
            "backend-updates-cleanup",
            JOBS_STREAM,
            updates_module.handle_cleanup,
            ack_wait=5 * 60,
            max_deliver=MAX_DELIVERIES,
        ),
        Consumer(
            CANDLES_PERSIST,
            "backend-candles-persist",
            JOBS_STREAM,
            lambda message: stream_live_module.handle_persist(app, message),
            ack_wait=30 * 60,
            max_deliver=MAX_DELIVERIES,
        ),
        Consumer(
            TRADES_BUILD,
            "backend-trades-build",
            JOBS_STREAM,
            lambda message: performance.handle_job(app, message),
            ack_wait=10 * 60,
            max_deliver=MAX_DELIVERIES,
        ),
        Consumer(
            UPDATES_NEW,
            "backend-updates",
            UPDATES_STREAM,
            updates_module.handle_new,
            ack_wait=60,
            max_deliver=-1,
            batch=50,
            signed=False,
            drain=updates_module.consume_new,
        ),
    ]


async def _subscribe(messaging: Messaging, js, consumer: Consumer):
    return await messaging.pull_subscribe(
        js,
        consumer.subject,
        durable=consumer.durable,
        stream=consumer.stream,
        config=ConsumerConfig(
            ack_policy=AckPolicy.EXPLICIT,
            ack_wait=consumer.ack_wait,
            max_deliver=consumer.max_deliver,
        ),
    )


async def _consume(subscription, consumer: Consumer) -> None:
    if consumer.drain is not None:
        await consumer.drain(subscription)
        return
    limit = asyncio.Semaphore(consumer.concurrency)
    running: set[asyncio.Task] = set()

    async def handle(message) -> None:
        if consumer.signed and not signing.accepted_or_older(message):
            log.warning("Ignored an unsigned job on %s", message.subject)
            try:
                await message.ack()
            finally:
                limit.release()
            return
        try:
            await consumer.handle(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Job on %s failed", consumer.subject)
            try:
                await message.nak(delay=RETRY_DELAY)
            except Exception:
                pass
        finally:
            limit.release()

    log.info("Listening for %s", consumer.subject)
    try:
        while True:
            try:
                messages = await subscription.fetch(consumer.batch, timeout=30)
            except nats.errors.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(2)
                continue
            for message in messages:
                await limit.acquire()
                if consumer.concurrency == 1:
                    await handle(message)
                    continue
                task = asyncio.create_task(handle(message), name=f"job {consumer.subject}")
                running.add(task)
                task.add_done_callback(running.discard)
    finally:
        for task in running:
            task.cancel()


async def run(app: FastAPI) -> None:
    url = nats_url()
    if not url:
        log.info("NATS_URL is empty: scheduled jobs are off")
        return
    messaging: Messaging = app.state.messaging
    messaging.nc = await _connect(url)
    signing.install(messaging.nc)
    js = messaging.nc.jetstream()
    plan = consumers(app)
    while True:
        try:
            await ensure_jobs_stream(js)
            await ensure_updates_stream(js)
            subscriptions = [await _subscribe(messaging, js, consumer) for consumer in plan]
            break
        except Exception:
            log.warning("JetStream not ready; retrying", exc_info=True)
            await asyncio.sleep(5)

    async def on_schedules(message) -> None:
        try:
            reply = await autologin.login_schedules()
        except Exception as exc:
            log.exception("Couldn't list login schedules")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    async def on_calendar(message) -> None:
        try:
            async with ReadSessionLocal() as db:
                snapshot = await calendar_store.snapshot(db)
            reply = {"ok": True, "calendar": snapshot}
        except Exception as exc:
            log.exception("Couldn't build the calendar snapshot")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    async def on_schedule_settings(message) -> None:
        try:
            reply = await schedules_module.schedules_reply()
        except Exception as exc:
            log.exception("Couldn't read the schedule settings")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    await messaging.nc.subscribe(LOGIN_SCHEDULES, cb=signing.require(on_schedules))
    await messaging.nc.subscribe(CALENDAR_SNAPSHOT, cb=on_calendar)
    await messaging.nc.subscribe(SCHEDULE_SETTINGS, cb=signing.require(on_schedule_settings))
    await position_check_module.serve(messaging.nc)
    await calendar_expiries.serve(messaging.nc)
    await stream_live_module.serve(app, messaging.nc)
    await history_service.serve(app, messaging.nc)
    await asyncio.gather(
        *(
            _consume(subscription, consumer)
            for subscription, consumer in zip(subscriptions, plan, strict=True)
        )
    )
