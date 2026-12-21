from __future__ import annotations

import logging
from collections import deque
from typing import Any

from core.marketdata.codec import HEADER, KIND_TICKS, MAX_BATCH, VERSION

from ..config.queues import DEFAULT_MAX_PAYLOAD, PAYLOAD_MARGIN
from ..queues.stages import Stage

log = logging.getLogger("volrix.stream")


class Message:
    __slots__ = ("subject", "body", "count", "headers", "parts", "open", "nbytes")

    def __init__(self, subject: str, body: bytes, count: int = -1, headers: dict[str, str] | None = None):
        self.subject = subject
        self.body = body
        self.count = count
        self.headers = headers
        self.parts: list[bytes] | None = None
        self.open = count >= 0
        self.nbytes = len(body)

    def payload(self) -> bytes:
        if self.count < 0:
            return self.body
        body = b"".join(self.parts) if self.parts else self.body
        return HEADER.pack(VERSION, KIND_TICKS, self.count) + body

    def size(self) -> int:
        return self.nbytes


class Distributor(Stage):
    max_batch = 5000
    unit = "bytes"

    def __init__(
        self, nc, high_water: int = 32 * 1024 * 1024, max_payload: int = DEFAULT_MAX_PAYLOAD
    ) -> None:
        super().__init__("nats", high_water)
        self.nc = nc
        self.default_max_payload = max_payload
        self.open_ticks: dict[str, Message] = {}
        self.merged = 0

    @property
    def max_payload(self) -> int:
        found = getattr(self.nc, "max_payload", None) if self.nc is not None else None
        limit = found if isinstance(found, int) and found > 0 else self.default_max_payload
        return limit - min(PAYLOAD_MARGIN, limit // 8)

    def per_message(self, record_size: int) -> int:
        return max(1, min(MAX_BATCH, (self.max_payload - HEADER.size) // record_size))

    def publish(self, subject: str, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self.put(Message(subject, payload, headers=headers), len(payload))

    def ticks(self, subject: str, body: bytes, count: int, record_size: int) -> None:
        found = self.open_ticks.get(subject)
        if found is not None and found.open:
            room = self.max_payload - HEADER.size
            if (
                found.count + count <= MAX_BATCH
                and found.size() + len(body) <= room // record_size * record_size
            ):
                if found.parts is None:
                    found.parts = [found.body]
                    found.body = b""
                found.parts.append(body)
                found.nbytes += len(body)
                found.count += count
                self.merged += 1
                self._grow(len(body))
                return
        message = Message(subject, body, count)
        self.open_ticks[subject] = message
        self.put(message, len(body))

    def take(self) -> deque[tuple[str, bytes, dict[str, str] | None]]:
        batch = []
        items = self.items
        while items and len(batch) < self.max_batch:
            entry = items.popleft()
            message = entry[1]
            if message.open:
                message.open = False
                if self.open_ticks.get(message.subject) is message:
                    del self.open_ticks[message.subject]
            batch.append(entry)
        self.flight = batch
        return deque((m.subject, m.payload(), m.headers) for _, m, _ in batch)

    def finish(self) -> None:
        for _, message, size in self.flight:
            if message.parts is not None:
                self._shrink(message.size() - size)
        super().finish()

    async def handle(self, items: deque[tuple[str, bytes, dict[str, str] | None]]) -> None:
        if self.nc is None:
            return
        publish = self.nc.publish
        while items:
            subject, data, headers = items[0]
            limit = getattr(self.nc, "max_payload", None)
            if isinstance(limit, int) and 0 < limit < len(data):
                self.errors += 1
                log.error("Dropped oversized %s message (%d bytes)", subject, len(data))
                items.popleft()
                continue
            if headers:
                await publish(subject, data, headers=headers)
            else:
                await publish(subject, data)
            items.popleft()

    def status(self) -> dict[str, Any]:
        return {**super().status(), "merged": self.merged}
