from __future__ import annotations

import asyncio
import logging
from datetime import date

import numpy as np

from core.greeks import wire
from core.greeks.book import Book, instrument_key
from core.marketdata import codec, store

from ..config.greeks import KEEP_MARKS_MS, MINUTE_MS, READ_KEYS

log = logging.getLogger("volrix.stream.greeks")


class GreeksStoreMixin:
    def defer(self, exchange: str, minute: int) -> None:
        if self.redis is None:
            return
        self.redo.add((exchange, minute, minute + MINUTE_MS))
        if self.running and (self.redo_task is None or self.redo_task.done()):
            self.redo_task = asyncio.create_task(self.retry_redo())

    async def flush_redo(self) -> None:
        async with self.redo_lock:
            pending = {}
            for window in self.redo:
                pending.setdefault(store.candle_day(window[1]), []).append(window)
            for day, windows in pending.items():
                await store.add_greeks_redo(self.redis, day, windows)
                self.redo.difference_update(windows)

    async def retry_redo(self) -> None:
        while self.redo:
            try:
                await self.flush_redo()
            except Exception:
                log.warning("Couldn't record pending Greeks minutes", exc_info=True)
                await asyncio.sleep(1)

    async def store_minute(
        self,
        exchange: str,
        minute: int,
        rows: np.ndarray,
        straddles: list,
        expected: frozenset[str],
        received: float,
    ) -> bool:
        if self.redis is None:
            return False
        async with self.storing:
            markers: dict[str | None, int] = {exchange: minute}
            wanted = self.expected.get(minute, frozenset()) | expected | {exchange}
            self.expected[minute] = wanted
            if minute > self.marker and wanted <= self.done.get(minute, set()) | {exchange}:
                markers[None] = minute
            try:
                self.counters["stored"] += await store.write_minute(
                    self.redis, minute, wire.members(rows), straddles, markers
                )
            except Exception:
                self.counters["errors"] += 1
                log.warning("Couldn't store Greeks for %s at %s", exchange, minute, exc_info=True)
                return False
            self.done.setdefault(minute, set()).add(exchange)
            if None in markers:
                self.marker = minute
            for old in [m for m in self.expected if m <= self.marker or m < minute - KEEP_MARKS_MS]:
                self.done.pop(old, None)
                self.expected.pop(old, None)
            self.publish_done(exchange, minute, int(rows.size), len(straddles))
            self.note(exchange, minute, "done_ms", received)
            return True

    async def day_candles(self, book: Book, day: date, first: int, upto: int) -> np.ndarray:
        keys = [instrument_key(i) for i in book.identifiers.tolist()]
        parts = []
        for start in range(0, len(keys), READ_KEYS):
            pipe = self.redis.pipeline(transaction=False)
            for key in keys[start : start + READ_KEYS]:
                pipe.zrangebyscore(store.bar_key(day, key), first, upto)
            rows = await pipe.execute()
            parts.append(b"".join(row[codec.HEADER.size :] for group in rows for row in group))
        candles = np.frombuffer(b"".join(parts), dtype=wire.CANDLE)
        candles = candles[(candles["minute"] >= first) & (candles["minute"] <= upto)]
        return candles[np.argsort(candles["minute"], kind="stable")]
