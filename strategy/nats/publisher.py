from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from core.messaging.messaging import UPDATES_NEW, encode

log = logging.getLogger("volrix.strategy")


class Publisher:
    def __init__(self, loop: asyncio.AbstractEventLoop, js: Any) -> None:
        self.loop = loop
        self.js = js
        self.queue: asyncio.Queue[tuple[str, bytes, dict | None]] = asyncio.Queue()

    def __call__(self, subject: str, payload: dict[str, Any], msg_id: str | None = None) -> None:
        headers = {"Nats-Msg-Id": msg_id} if msg_id else None
        self.loop.call_soon_threadsafe(self.queue.put_nowait, (subject, encode(payload), headers))

    def alert(self, payload: dict[str, Any]) -> None:
        self(UPDATES_NEW, payload, f"u:{uuid.uuid4().hex}")

    async def run(self) -> None:
        while True:
            subject, data, headers = await self.queue.get()
            delay = 0.5
            while True:
                try:
                    await self.js.publish(subject, data, headers=headers, timeout=5)
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("Publishing on %s failed (%s); retrying", subject, type(exc).__name__)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 10)
            self.queue.task_done()

    async def drain(self, seconds: float = 3.0) -> None:
        try:
            await asyncio.wait_for(self.queue.join(), seconds)
        except TimeoutError:
            log.warning("Stopped with %d event(s) unpublished", self.queue.qsize())
