from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from core.marketdata import store
from core.messaging.messaging import (
    ensure_jobs_stream,
    ensure_updates_stream,
    nats_url,
)
from core.security import credentials, signing

from ..config.control import STOP_GRACE, SWITCH_INTERVAL
from ..nats.connection import _connect
from .service import StreamService

try:
    import uvloop
except ImportError:
    uvloop = None

log = logging.getLogger("volrix.stream")


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the stream service needs NATS.")
    nc = await _connect(url)
    signing.install(nc)
    js = nc.jetstream()
    while True:
        try:
            await ensure_updates_stream(js)
            await ensure_jobs_stream(js)
            break
        except Exception:
            log.warning("JetStream not ready; retrying")
            await asyncio.sleep(3)
    redis_url = store.redis_url()
    redis = store.connect(redis_url) if redis_url else None
    ticks_dir = os.environ.get("TICKS_DIR", "").strip() or None
    service = StreamService(nc, redis, js, ticks_dir)
    log.info(
        "Stream service up (Redis %s, tick files %s)", credentials.public_url(redis_url) or "off", ticks_dir or "off"
    )
    try:
        await service.run(stop)
    finally:
        if redis is not None:
            await redis.aclose()
        try:
            await asyncio.wait_for(nc.drain(), 2)
        except Exception:
            pass


def main() -> None:
    sys.setswitchinterval(SWITCH_INTERVAL)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        work = asyncio.create_task(run(stop), name="service")
        asked = asyncio.create_task(stop.wait(), name="stop")
        await asyncio.wait({work, asked}, return_when=asyncio.FIRST_COMPLETED)
        asked.cancel()
        if not work.done():
            try:
                await asyncio.wait_for(work, STOP_GRACE)
            except (TimeoutError, asyncio.CancelledError):
                log.warning("Stopped without waiting for the step in progress")
        else:
            work.result()

    if uvloop is None:
        asyncio.run(_main())
    else:
        uvloop.run(_main())
