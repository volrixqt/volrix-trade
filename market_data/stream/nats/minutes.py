from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

from core.marketdata.codec import MinuteReady, encode_minute, minute_headers
from core.messaging.messaging import MD_MINUTE_EXCHANGE


@dataclass(slots=True)
class PendingMinute:
    exchange: str
    minute: int
    expected: tuple[str, ...]
    candles: int
    received: float = field(default_factory=time.perf_counter)
    bars_stored: bool = False
    greeks: tuple[int, bool] | None = None


class MinuteEvents:
    def __init__(
        self, publish: Callable[[str, bytes, dict[str, str]], None], note: Callable[[str, int, str, float], None]
    ) -> None:
        self.publish = publish
        self.note = note
        self.pending: dict[str, deque[PendingMinute]] = defaultdict(deque)

    def add(self, exchange: str, minute: int, expected: tuple[str, ...], candles: int) -> PendingMinute:
        item = PendingMinute(exchange, minute, expected, candles)
        self.pending[exchange].append(item)
        return item

    def bars_done(self, item: PendingMinute) -> None:
        item.bars_stored = True
        self.flush(item.exchange)

    def greeks_done(self, item: PendingMinute, count: int, included: bool) -> None:
        item.greeks = count, included
        self.flush(item.exchange)

    def flush(self, exchange: str) -> None:
        pending = self.pending[exchange]
        while pending and pending[0].bars_stored and pending[0].greeks is not None:
            item = pending.popleft()
            ready = MinuteReady(item.minute, exchange, item.candles, *item.greeks)
            self.publish(
                MD_MINUTE_EXCHANGE.format(exchange=exchange),
                encode_minute(ready),
                minute_headers(item.minute, exchange, item.expected),
            )
            self.note(exchange, item.minute, "minute_ms", item.received)
