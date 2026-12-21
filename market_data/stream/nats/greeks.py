from __future__ import annotations

import json
from typing import Any

import numpy as np

from core.greeks import wire
from core.marketdata.codec import HEADER
from core.messaging.messaging import MD_GREEKS, MD_GREEKS_DONE, MD_STRADDLE, encode

from ..config.queues import DEFAULT_MAX_PAYLOAD


class GreeksPublishMixin:
    def payload_limit(self) -> int:
        owner = getattr(self.publish, "__self__", None)
        return getattr(owner, "max_payload", DEFAULT_MAX_PAYLOAD)

    def publish_greeks(self, records: np.ndarray) -> None:
        limit = self.payload_limit()
        if limit < HEADER.size + wire.RECORD.itemsize:
            self.counters["errors"] += 1
            return
        for segment, payload in wire.messages(records, max_payload=limit):
            self.publish(MD_GREEKS.format(segment=segment), payload)
            self.counters["published"] += 1

    def publish_straddles(self, rows: list, final: bool) -> None:
        by_segment: dict[str, list[bytes]] = {}
        limit = self.payload_limit()
        for row in rows:
            data = json.dumps({**row.to_dict(), "final": final}, separators=(",", ":")).encode()
            if len(data) + 2 > limit:
                self.counters["errors"] += 1
                continue
            by_segment.setdefault(row.segment, []).append(data)
        for segment, items in by_segment.items():
            subject = MD_STRADDLE.format(segment=segment)
            chunk = []
            size = 2
            for data in items:
                if chunk and size + 1 + len(data) > limit:
                    self.publish(subject, b"[" + b",".join(chunk) + b"]")
                    chunk = []
                    size = 2
                size += len(data) + bool(chunk)
                chunk.append(data)
            if chunk:
                self.publish(subject, b"[" + b",".join(chunk) + b"]")
            if final:
                self.counters["straddles"] += len(items)

    def publish_done(
        self, exchange: str, minute: int, rows: int | None = None, straddles: int | None = None
    ) -> None:
        payload: dict[str, Any] = {"exchange": exchange, "minute": minute}
        if rows is not None:
            payload["rows"] = rows
        if straddles is not None:
            payload["straddles"] = straddles
        self.publish(MD_GREEKS_DONE.format(exchange=exchange), encode(payload))
        self.counters["done"] += 1
