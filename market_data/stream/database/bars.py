from __future__ import annotations

import logging
from collections.abc import Callable

from core.marketdata import store
from core.marketdata.ticks import Candle

from ..config.queues import REDIS_BARS
from ..queues.stages import Stage

log = logging.getLogger("volrix.stream.stages")


class RedisStage(Stage):
    max_size = REDIS_BARS
    yields = 1

    def __init__(self, redis, high_water: int = 1_000_000) -> None:
        super().__init__("redis", high_water)
        self.redis = redis

    def bar(self, candle: Candle, payload: bytes) -> bool:
        return self.bars([(candle, payload)])

    def bars(self, items: list[tuple[Candle, bytes]]) -> bool:
        for start in range(0, len(items), REDIS_BARS):
            chunk = items[start : start + REDIS_BARS]
            self.put(("bars", chunk, None), len(chunk))
        return True

    def mark(self, minute: int | None, stored: Callable[[], None] | None = None) -> bool:
        return self.put(("mark", minute, stored), 0)

    def finish(self) -> None:
        callbacks = [item[2] for _, item, _ in self.flight if item[2] is not None]
        super().finish()
        for stored in callbacks:
            stored()

    async def handle(self, items: list[tuple]) -> None:
        if self.redis is None:
            return
        bars = [bar for kind, found, _ in items if kind == "bars" for bar in found]
        marks = [found for kind, found, _ in items if kind == "mark" and found is not None]
        await store.write_chunks(self.redis, bars, max(marks) if marks else None)

    async def watermark(self) -> int | None:
        if self.redis is None:
            return None
        try:
            return await store.minute_mark(self.redis)
        except Exception:
            log.warning("Couldn't read the closed-minute watermark from Redis", exc_info=True)
            return None
