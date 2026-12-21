from __future__ import annotations

import asyncio
import logging

from ..candles.engine import CandleEngine
from ..config.hub import CLOSE_SLICE

log = logging.getLogger("volrix.stream.hub")


class TimerMixin:
    def _engine(self, segments=()) -> CandleEngine:
        return CandleEngine(
            self.sessions, segments, counters=self.counters, slice_size=CLOSE_SLICE if self.background else 0
        )

    def advance(self, now_ms: int | None = None) -> None:
        if self.plan is None:
            return
        self._emit(self.engine.advance(self.wall_ms() if now_ms is None else now_ms))
        if self.engine.closing:
            self.closer.set()

    def close_some(self, now_ms: int | None = None) -> bool:
        engine = self.engine
        if engine.closing:
            self._emit(engine.drain(self.wall_ms() if now_ms is None else now_ms))
        return engine.closing

    async def run_closer(self) -> None:
        self.background = True
        self.engine.slice_size = CLOSE_SLICE
        try:
            while True:
                await self.closer.wait()
                self.closer.clear()
                while self.engine.closing:
                    try:
                        self.close_some()
                    except Exception:
                        log.exception("Couldn't close the minute")
                        break
                    await asyncio.sleep(0)
        finally:
            self.background = False
            self.engine.slice_size = 0

    async def run_timer(self) -> None:
        while True:
            if self.plan is None or (not self.plan.instruments and not self.builder.count_running()):
                self.wake_at = 0
                self.rearm.clear()
                await self.rearm.wait()
                continue
            now_ms = self.wall_ms()
            wake = self.engine.next_wake(now_ms)
            self.wake_at = wake
            self.rearm.clear()
            try:
                await asyncio.wait_for(self.rearm.wait(), max(wake - now_ms, 1) / 1000)
                continue
            except TimeoutError:
                pass
            try:
                self.advance()
            except Exception:
                log.exception("Couldn't close the minute")
