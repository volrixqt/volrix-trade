from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

from core.marketdata.ticks import TickBatch

from ..config.queues import BEHIND_MS, RETRY_FIRST, RETRY_MAX

log = logging.getLogger("volrix.stream.stages")


def _age_ms(since: float | None, now: float) -> int:
    return int((now - since) * 1000) if since is not None else 0


class Backlog:
    unit = "items"
    behind_ms = BEHIND_MS

    def __init__(self, name: str, high_water: int) -> None:
        self.name = name
        self.high_water = high_water
        self.low_water = high_water // 2
        self.pending = 0
        self.roomy = asyncio.Event()
        self.roomy.set()
        self.waits = 0
        self.behind = False
        self.worst_ms = 0

    def _grow(self, size: int) -> None:
        self.pending += size
        if self.pending >= self.high_water and self.roomy.is_set():
            self.roomy.clear()

    def _shrink(self, size: int) -> None:
        self.pending -= size
        if self.pending <= self.low_water and not self.roomy.is_set():
            self.roomy.set()

    @property
    def full(self) -> bool:
        return not self.roomy.is_set()

    async def room(self) -> None:
        if not self.roomy.is_set():
            self.waits += 1
            await self.roomy.wait()

    def oldest(self) -> float | None:
        raise NotImplementedError

    def lag_ms(self, now: float | None = None) -> int:
        age = _age_ms(self.oldest(), time.monotonic() if now is None else now)
        return max(0, age - int(getattr(self, "linger", 0.0) * 1000))

    def check(self, now: float | None = None, behind_ms: int | None = None) -> str | None:
        limit = self.behind_ms if behind_ms is None else behind_ms
        age = self.lag_ms(now)
        if age > self.worst_ms:
            self.worst_ms = age
        if age > limit and not self.behind:
            self.behind = True
            log.warning(
                "%s is behind: oldest item %.1f s old, %d queued", self.name, age / 1000, self.pending
            )
            return "behind"
        if age <= limit and self.behind:
            self.behind = False
            log.info("%s caught up", self.name)
            return "caught_up"
        return None

    def status(self) -> dict[str, Any]:
        return {
            "queued": self.pending,
            "unit": self.unit,
            "high_water": self.high_water,
            "oldest_ms": self.lag_ms(),
            "worst_ms": self.worst_ms,
            "behind": self.behind,
            "waits": self.waits,
        }


class InProcessInput(Backlog):
    def __init__(self, high_water: int = 5000) -> None:
        super().__init__("input", high_water)
        self.items: deque[tuple[float, TickBatch]] = deque()
        self.ready = asyncio.Event()
        self.received = 0

    def put(self, batch: TickBatch) -> bool:
        self.items.append((time.monotonic(), batch))
        self.received += 1
        self._grow(1)
        self.ready.set()
        return True

    def take(self) -> TickBatch | None:
        if not self.items:
            return None
        _, batch = self.items.popleft()
        self._shrink(1)
        return batch

    async def get(self) -> TickBatch:
        while not self.items:
            self.ready.clear()
            await self.ready.wait()
        return self.take()

    def oldest(self) -> float | None:
        return self.items[0][0] if self.items else None

    def status(self) -> dict[str, Any]:
        return {**super().status(), "received": self.received}


class Stage(Backlog):
    max_batch = 1000
    max_size = 0
    linger = 0.0
    yields = 0

    def __init__(self, name: str, high_water: int) -> None:
        super().__init__(name, high_water)
        self.items: deque[tuple[float, Any, int]] = deque()
        self.ready = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.closing = asyncio.Event()
        self.flush = asyncio.Event()
        self.flight: list[tuple[float, Any, int]] = []
        self.done = 0
        self.errors = 0

    def put(self, item: Any, size: int = 1) -> bool:
        self.items.append((time.monotonic(), item, size))
        self._grow(size)
        self.idle.clear()
        self.ready.set()
        if self.linger and self._full_batch():
            self.flush.set()
        return True

    def has_work(self) -> bool:
        return bool(self.items)

    def take(self) -> list[Any]:
        batch = []
        items = self.items
        limit = self.max_size
        size = 0
        while items and len(batch) < self.max_batch:
            if limit and batch and size + items[0][2] > limit:
                break
            entry = items.popleft()
            size += entry[2]
            batch.append(entry)
        self.flight = batch
        return [item for _, item, _ in batch]

    def finish(self) -> None:
        flown, self.flight = self.flight, []
        self.done += len(flown)
        self._shrink(sum(size for _, _, size in flown))
        if not self.has_work():
            self.ready.clear()
            self.idle.set()

    def oldest(self) -> float | None:
        if self.flight:
            return self.flight[0][0]
        return self.items[0][0] if self.items else None

    async def handle(self, items: list[Any]) -> None:
        raise NotImplementedError

    def _full_batch(self) -> bool:
        return len(self.items) >= self.max_batch or bool(self.max_size and self.pending >= self.max_size)

    async def _linger(self) -> None:
        if not self.linger or self.closing.is_set() or self._full_batch():
            return
        remaining = self.items[0][0] + self.linger - time.monotonic()
        if remaining > 0:
            self.flush.clear()
            try:
                await asyncio.wait_for(self.flush.wait(), remaining)
            except TimeoutError:
                pass

    async def run(self) -> None:
        while True:
            await self.ready.wait()
            if not self.has_work():
                self.ready.clear()
                self.idle.set()
                continue
            await self._linger()
            for _ in range(self.yields):
                await asyncio.sleep(0)
            items = self.take()
            delay = RETRY_FIRST
            while True:
                try:
                    await self.handle(items)
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.errors += 1
                    log.warning(
                        "%s: couldn't handle %d item(s); retrying", self.name, len(items), exc_info=True
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, RETRY_MAX)
            self.finish()

    async def drain(self) -> None:
        self.closing.set()
        self.flush.set()
        await self.idle.wait()

    def status(self) -> dict[str, Any]:
        return {**super().status(), "done": self.done, "errors": self.errors}
