from __future__ import annotations

import asyncio
import logging

from ..config.nats import CLOCK_INTERVAL, CLOCK_SLACK
from .heartbeat import beat

log = logging.getLogger("volrix.legs")


class ClockMixin:
    async def clock(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            beat()
            try:
                self.manager.tick_clock()
            except Exception:
                log.exception("Leg timers failed")
            try:
                await asyncio.wait_for(stop.wait(), self.clock_wait())
            except TimeoutError:
                pass

    def clock_wait(self) -> float:
        horizon = int(CLOCK_INTERVAL * 1000)
        try:
            now = self.manager.clock()
            due = self.manager.next_due(now, horizon)
        except Exception:
            return CLOCK_INTERVAL
        return max(due - now, 0) / 1000 + CLOCK_SLACK
