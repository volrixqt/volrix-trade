from __future__ import annotations

import asyncio

from core.messaging.messaging import (
    MD_STATUS,
    encode,
)

from ..config.control import STATUS_EVERY


class StatusPublishMixin:
    async def publish_status(self) -> None:
        while True:
            await asyncio.sleep(STATUS_EVERY)
            try:
                await self.nc.publish(MD_STATUS, encode(self.status()))
            except Exception:
                pass
