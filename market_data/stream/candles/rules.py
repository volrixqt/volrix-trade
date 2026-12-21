from __future__ import annotations

from collections import deque

from core.marketdata.ticks import SEGMENT_EXCHANGE, Tick, split_key

from ..config.candles import AHEAD_MS, CLOSE_FALLBACK_MS, FEED_LIVE_MS, TIMER_SLACK_MS
from .clock import MINUTE, minute_of


def _not_ahead(at: int, tick: Tick) -> int:
    return tick.recv_ts if at > tick.recv_ts + AHEAD_MS else at


def _earlier(seq: int | None, than: int | None) -> bool:
    return seq is not None and than is not None and seq < than


def trade_time(tick: Tick) -> int:
    return _not_ahead(tick.ts or tick.ltt or tick.recv_ts, tick)


NEVER = 1 << 62

BY_TICK, BY_CROSSING, BY_FALLBACK, BY_STOP, BY_CLOCK = range(5)
REASONS = ("tick", "crossing", "fallback", "stop", "clock")


def exchange_of(key: str) -> str:
    return SEGMENT_EXCHANGE[split_key(key)[0]]


class MinuteGate:
    def __init__(
        self,
        grace_ms: int = 0,
        fallback_ms: int = CLOSE_FALLBACK_MS,
        live_ms: int = FEED_LIVE_MS,
        clock_ms: int | None = None,
    ) -> None:
        self.grace_ms = grace_ms
        self.fallback_ms = fallback_ms
        self.live_ms = live_ms
        self.clock_ms = clock_ms
        self.seen = 0
        self.edge = 0
        self.reached = 0
        self.first = ""
        self.crossings: deque[tuple[int, int, str]] = deque()
        self.feeds: dict[str, tuple[int, int]] = {}

    @property
    def limit_ms(self) -> int:
        return self.fallback_ms if self.clock_ms is None else self.clock_ms

    def saw(self, feed: str, at: int, now_ms: int) -> int | None:
        if now_ms > self.seen:
            self.seen = now_ms
        boundary = minute_of(at)
        lane = self.feeds.get(feed)
        if lane is None or boundary > lane[0]:
            self.feeds[feed] = (boundary, now_ms)
        if boundary <= self.edge or self.clock_ms is not None:
            return None
        self.edge = boundary
        deadline = max(now_ms, boundary) + self.grace_ms
        self.crossings.append((boundary, deadline, feed))
        return deadline

    def ready(self, now_ms: int) -> None:
        crossings = self.crossings
        while crossings and crossings[0][1] <= now_ms:
            boundary, _deadline, feed = crossings.popleft()
            if boundary > self.reached:
                self.reached = boundary
                self.first = feed

    def due(self, closed_before: int, now_ms: int) -> tuple[int, int]:
        current = minute_of(now_ms)
        if closed_before >= current:
            return closed_before, BY_CROSSING
        quiet = now_ms - self.seen > self.live_ms
        if self.clock_ms is not None:
            reach = current if quiet else minute_of(now_ms - self.clock_ms)
            return max(reach, closed_before), BY_CLOCK
        reach = current if quiet else min(self.reached, current)
        forced = minute_of(now_ms - self.fallback_ms)
        if forced > reach:
            return max(forced, closed_before), BY_FALLBACK
        return max(reach, closed_before), BY_CROSSING

    def next_wake(self, closed_before: int, now_ms: int) -> int:
        current = minute_of(now_ms)
        wake = current + MINUTE + TIMER_SLACK_MS
        if closed_before < current:
            pending = closed_before + MINUTE if closed_before else current
            wake = min(wake, pending + self.limit_ms)
            if self.seen:
                wake = min(wake, max(self.seen + self.live_ms + 1, pending))
        if self.crossings and self.crossings[0][1] < wake:
            wake = self.crossings[0][1]
        return wake
