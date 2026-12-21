from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from core.messaging.messaging import ORDER_EVENT, UPDATES_NEW, encode

log = logging.getLogger("volrix.engine")

PUBLISH_WINDOW = 200
PUBLISH_TIMEOUT = 5.0


class Publisher:
    def __init__(self, window: int = PUBLISH_WINDOW) -> None:
        self.queue: asyncio.Queue[tuple[str, bytes, dict | None]] = asyncio.Queue()
        self.js = None
        self.window = window
        self.published = 0
        self.retries = 0

    def __call__(self, account_id: int, payload: dict[str, Any], msg_id: str | None) -> None:
        headers = {"Nats-Msg-Id": msg_id} if msg_id else None
        self.queue.put_nowait((ORDER_EVENT.format(account_id=account_id), encode(payload), headers))

    def alert(self, payload: dict[str, Any]) -> None:
        headers = {"Nats-Msg-Id": f"u:{uuid.uuid4().hex}"}
        self.queue.put_nowait((UPDATES_NEW, encode(payload), headers))

    def _take(self, first: tuple[str, bytes, dict | None]) -> list[tuple[str, bytes, dict | None]]:
        batch = [first]
        while len(batch) < self.window:
            try:
                batch.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return batch

    async def _send(self, batch: list[tuple[str, bytes, dict | None]]) -> int:
        futures = []
        for subject, data, headers in batch:
            futures.append(
                await self.js.publish_async(subject, data, headers=headers, wait_stall=PUBLISH_TIMEOUT)
            )
        results = await asyncio.wait_for(asyncio.gather(*futures, return_exceptions=True), PUBLISH_TIMEOUT)
        for index, result in enumerate(results):
            if isinstance(result, BaseException):
                log.warning("Publishing an order event failed (%s); resending from it", type(result).__name__)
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
                    log.warning("Publishing %d order event(s) failed (%s); retrying", len(batch), type(exc).__name__)
                    sent = 0
                self.published += sent
                for _ in range(sent):
                    self.queue.task_done()
                batch = batch[sent:]
                if batch:
                    self.retries += 1
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 10)


async def _flush(publisher: Publisher) -> None:
    await publisher.queue.join()
