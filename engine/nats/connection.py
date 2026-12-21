from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import nats

from core.security import credentials

log = logging.getLogger("volrix.engine")


async def _connect(url: str, reconnected: Callable[[], Awaitable[None]] | None = None):
    options = credentials.nats_options()
    if reconnected is not None:
        options = {**options, "reconnected_cb": reconnected}
    delay = 1.0
    while True:
        try:
            return await nats.connect(
                url,
                name="engine",
                connect_timeout=5,
                max_reconnect_attempts=-1,
                reconnect_time_wait=2,
                **options,
            )
        except Exception as exc:
            log.warning(
                "NATS not reachable at %s (%s); retrying", credentials.public_url(url), credentials.reason(exc)
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
