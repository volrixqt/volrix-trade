from __future__ import annotations

import asyncio
import collections
import logging
import time
from typing import Any

from core.messaging.messaging import encode

from ..config.nats import ORDER_PREFIX, PUBLISH_TIMEOUT, PUBLISH_WINDOW

log = logging.getLogger("volrix.legs")

Item = tuple[str, bytes, dict | None]


class Lanes:
    def __init__(self) -> None:
        self.orders: collections.deque[Item] = collections.deque()
        self.rest: collections.deque[Item] = collections.deque()

    def append(self, item: Item) -> None:
        (self.orders if item[0].startswith(ORDER_PREFIX) else self.rest).append(item)

    def popleft(self) -> Item:
        return self.orders.popleft() if self.orders else self.rest.popleft()

    def urgent(self) -> bool:
        return bool(self.orders)

    def __len__(self) -> int:
        return len(self.orders) + len(self.rest)

    def __bool__(self) -> bool:
        return bool(self.orders) or bool(self.rest)

    def __repr__(self) -> str:
        return f"Lanes(orders={len(self.orders)}, rest={len(self.rest)})"


class LaneQueue(asyncio.Queue):
    def _init(self, maxsize: int) -> None:
        self._queue = Lanes()

    def urgent(self) -> bool:
        return self._queue.urgent()


class Publisher:
    def __init__(self, window: int = PUBLISH_WINDOW) -> None:
        self.queue: LaneQueue = LaneQueue()
        self.js = None
        self.window = window
        self.queued = 0
        self.handed = 0
        self.published = 0
        self.retries = 0
        self.watching: list[tuple[int, asyncio.Future, asyncio.Future]] = []

    def __call__(self, subject: str, payload: dict[str, Any], msg_id: str | None) -> None:
        headers = {"Nats-Msg-Id": msg_id} if msg_id else None
        self.queue.put_nowait((subject, encode(payload), headers))
        self.queued += 1

    def raw(self, subject: str, data: bytes, headers: dict | None) -> None:
        self.queue.put_nowait((subject, data, headers))
        self.queued += 1

    def watch(self) -> tuple[asyncio.Future, asyncio.Future]:
        loop = asyncio.get_running_loop()
        handed, stored = loop.create_future(), loop.create_future()
        self.watching.append((self.queued, handed, stored))
        self._wake()
        return handed, stored

    def _wake(self) -> None:
        if not self.watching:
            return
        now = time.perf_counter()
        left = []
        for through, handed, stored in self.watching:
            if not handed.done() and self.handed >= through:
                handed.set_result(now)
            if not stored.done() and self.published >= through:
                stored.set_result(now)
            if not stored.done():
                left.append((through, handed, stored))
        self.watching = left

    def _take(self, first: Item) -> list[Item]:
        batch = [first]
        orders = first[0].startswith(ORDER_PREFIX)
        while len(batch) < self.window and (not orders or self.queue.urgent()):
            try:
                batch.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return batch

    async def _send(self, batch: list[Item]) -> int:
        futures = []
        first = self.published
        for index, (subject, data, headers) in enumerate(batch):
            futures.append(
                await self.js.publish_async(subject, data, headers=headers, wait_stall=PUBLISH_TIMEOUT)
            )
            self.handed = max(self.handed, first + index + 1)
        self._wake()
        results = await asyncio.wait_for(asyncio.gather(*futures, return_exceptions=True), PUBLISH_TIMEOUT)
        for index, result in enumerate(results):
            if isinstance(result, BaseException):
                log.warning("Publishing on %s failed (%s); resending from it", batch[index][0], result)
                return index
        return len(batch)

    async def run(self) -> None:
        while True:
            batch = self._take(await self.queue.get())
            delay = 0.5
            while batch:
                try:
                    sent = await self._send(batch)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning(
                        "Publishing %d message(s) failed (%s); retrying", len(batch), type(exc).__name__
                    )
                    sent = 0
                self.published += sent
                for _ in range(sent):
                    self.queue.task_done()
                self._wake()
                batch = batch[sent:]
                if batch:
                    self.retries += 1
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 10)
