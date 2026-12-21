from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path

import nats

from core.messaging.messaging import ensure_jobs_stream, nats_url
from core.security import credentials, signing

from ..nats.publisher import Publisher
from .scheduler import Scheduler, utcnow

log = logging.getLogger("volrix.scheduler")

HEARTBEAT = Path("/tmp/scheduler-heartbeat")


async def _sleep(stop: asyncio.Event, wake: asyncio.Event, seconds: float) -> None:
    waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(wake.wait())]
    try:
        await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the scheduler has nothing to publish to.")
    nc = await nats.connect(
        url,
        name="scheduler",
        connect_timeout=5,
        max_reconnect_attempts=-1,
        reconnect_time_wait=2,
        **credentials.nats_options(),
    )
    signing.install(nc)
    js = nc.jetstream()
    while True:
        try:
            await ensure_jobs_stream(js)
            break
        except Exception:
            log.warning("JetStream not ready; retrying")
            await asyncio.sleep(3)
    publish = Publisher(js)
    scheduler = Scheduler(nc, publish)
    await scheduler.subscribe()
    await scheduler.refresh()

    now = utcnow()
    for job in scheduler.plan.jobs:
        log.info(
            "%s: %s, %s IST, next at %s",
            job.name,
            job.description,
            job.at.strftime("%H:%M"),
            scheduler.plan.next_at[job.name].isoformat(timespec="minutes"),
        )
    await scheduler.startup(now)

    while not stop.is_set():
        HEARTBEAT.touch()
        scheduler.wake.clear()
        await scheduler.refresh()
        wait = await scheduler.tick()
        await _sleep(stop, scheduler.wake, wait)
    await nc.drain()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
