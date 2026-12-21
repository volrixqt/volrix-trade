from __future__ import annotations

import asyncio
import gc
import logging
import signal
import time
from typing import Any

import nats

from core.marketdata import store
from core.messaging.messaging import (
    ensure_order_streams,
    ensure_strategy_streams,
    ensure_updates_stream,
    nats_url,
)
from core.security import credentials, signing
from core.security.assignment import LegsGuard
from core.system.process import answer, figure

from .heartbeat import beat
from .publisher import Publisher
from .subscriptions import LegService

log = logging.getLogger("volrix.legs")


async def _connect(url: str, reconnected=None):
    options = credentials.nats_options()
    delay = 1.0
    while True:
        try:
            return await nats.connect(
                url,
                name="legs",
                connect_timeout=5,
                max_reconnect_attempts=-1,
                reconnect_time_wait=2,
                pending_size=64 * 1024 * 1024,
                **({"reconnected_cb": reconnected} if reconnected is not None else {}),
                **options,
            )
        except Exception as exc:
            log.warning(
                "NATS not reachable at %s (%s); retrying", credentials.public_url(url), credentials.reason(exc)
            )
            beat()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


def legs_figures(service: LegService) -> list[dict[str, Any]]:
    status = service.manager.status()
    return [figure("open legs", status["open"]), figure("legs", status["legs"])]


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the leg handler needs NATS.")
    beat()
    guards: list[LegsGuard] = []

    async def reconnected() -> None:
        for guard in guards:
            guard.forget_all()
        log.info("NATS reconnected: the cached strategy account links are asked again")

    nc = await _connect(url, reconnected)
    signing.install(nc)
    js = nc.jetstream()
    while not stop.is_set():
        try:
            await ensure_order_streams(js)
            await ensure_strategy_streams(js)
            await ensure_updates_stream(js)
            break
        except Exception:
            log.warning("JetStream not ready; retrying")
            beat()
            await asyncio.sleep(3)
    redis_url = store.redis_url()
    redis = store.connect(redis_url) if redis_url else None
    publisher = Publisher()
    publisher.js = js
    publishing = asyncio.create_task(publisher.run(), name="publish")
    service = LegService(nc, js, redis, publisher)
    service.guard = LegsGuard(nc, service.manager.legs.get)
    guards.append(service.guard)
    await answer(nc, "legs", lambda: legs_figures(service))
    tasks: list[asyncio.Task] = []
    started = time.monotonic()
    try:
        if await service.start(stop):
            log.info(
                "Leg handler ready in %.1f s (Redis %s)",
                time.monotonic() - started,
                credentials.public_url(redis_url) or "off",
            )
            gc.freeze()
            tasks = [
                asyncio.create_task(service.consume(stop), name="order events"),
                asyncio.create_task(service.clock(stop), name="clock"),
                asyncio.create_task(service.keep_calendar(stop), name="calendar"),
                asyncio.create_task(service.watch_positions(stop), name="positions"),
            ]
            await stop.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(publisher.queue.join(), 3)
        except TimeoutError:
            log.warning("Stopped with %d message(s) unpublished", publisher.queue.qsize())
        publishing.cancel()
        if redis is not None:
            try:
                await redis.aclose()
            except Exception:
                pass
        try:
            await asyncio.wait_for(nc.drain(), 3)
        except Exception:
            pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
