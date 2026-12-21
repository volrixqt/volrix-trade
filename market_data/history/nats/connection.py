from __future__ import annotations

import asyncio
import logging

import nats
import nats.errors

from core.security import credentials

log = logging.getLogger("volrix.history")


async def _connect(url: str):
    options = credentials.nats_options()
    delay = 1.0
    while True:
        try:
            return await nats.connect(
                url,
                name="history",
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
