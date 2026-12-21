from __future__ import annotations

import asyncio
import logging
import signal

from core.marketdata import store
from core.marketdata.history import spool_dir
from core.messaging.messaging import (
    nats_url,
)
from core.security import credentials, signing

from ..config.control import workers_from_env
from ..nats.connection import _connect
from .service import HistoryService

log = logging.getLogger("volrix.history")


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the history service needs NATS.")
    nc = await _connect(url)
    signing.install(nc)
    redis_url = store.redis_url()
    redis = store.connect(redis_url) if redis_url else None
    service = HistoryService(nc, nc.jetstream(), spool_dir(), workers_from_env(), redis=redis)
    log.info(
        "History service up (store %s, DuckDB memory %s, spool %s, %s workers, Redis %s)",
        service.keeper.store.path,
        service.keeper.store.memory_limit,
        service.spool,
        service.download_workers or "automatic",
        credentials.public_url(redis_url) or "off",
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
