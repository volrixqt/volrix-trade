from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from core.marketdata.ticks import EXCHANGES, SEGMENT_EXCHANGE, Tick

from ..config.candles import CLOCK_CLOSE_MS, CLOSE_GRACE_MS, EXCHANGE_FALLBACK_MS, TRADE_CANDLES, close_rules
from .builder import CandleBuilder, Result
from .clock import MINUTE, SessionClock, minute_of
from .rules import BY_CLOCK, BY_CROSSING, BY_FALLBACK, BY_STOP, NEVER, REASONS, MinuteGate


@dataclass
class EngineCounters:
    exchange_events: int = 0
    closes_by_crossing: int = 0
    closes_by_fallback: int = 0
    closes_by_clock: int = 0


@dataclass(slots=True)
class Job:
    exchange: str
    boundary: int
    by: int
    keys: list[str]
    index: int = 0
    first: str = ""


class CandleEngine:
    def __init__(
        self,
        sessions: SessionClock,
        segments: Iterable[str] = (),
        *,
        on_late: Callable[[Tick, int], None] | None = None,
        counters: Any = None,
        slice_size: int = 0,
        clock_ms: dict[str, int | None] | None = None,
    ) -> None:
        self.sessions = sessions
        self.segments = set(segments)
        self.exchange_segments = {
            exchange: tuple(sorted(s for s in self.segments if SEGMENT_EXCHANGE.get(s) == exchange))
            for exchange in EXCHANGES
        }
        self.builder = CandleBuilder(sessions, on_late=on_late)
        self.clock_ms = close_rules() if clock_ms is None else {**CLOCK_CLOSE_MS, **clock_ms}
        self.gates = {
            exchange: MinuteGate(
                CLOSE_GRACE_MS[exchange],
                EXCHANGE_FALLBACK_MS[exchange],
                clock_ms=self.clock_ms[exchange],
            )
            for exchange in EXCHANGES
        }
        self.stamps: dict[str, tuple[str, int | None]] = {}
        self.jobs: deque[Job] = deque()
        self.final = dict.fromkeys(EXCHANGES, 0)
        self.exchange_emitted = dict.fromkeys(EXCHANGES, 0)
        self.minute_closes: dict[str, deque[dict[str, Any]]] = {
            exchange: deque(maxlen=30) for exchange in EXCHANGES
        }
        self.close_totals = {exchange: [0] * len(REASONS) for exchange in EXCHANGES}
        self.counters = counters if counters is not None else EngineCounters()
        self.slice_size = slice_size

    @property
    def closing(self) -> bool:
        return bool(self.jobs)

    @property
    def watermark(self) -> int:
        return max(self.exchange_emitted.values())

    @property
    def feed_closes(self) -> dict[str, dict[str, dict[str, int]]]:
        out: dict[str, dict[str, dict[str, int]]] = {}
        for exchange, gate in self.gates.items():
            for feed, (boundary, crossed) in gate.feeds.items():
                out.setdefault(feed, {})[exchange] = {
                    "minute": boundary - MINUTE,
                    "crossed_ms": crossed - boundary,
                }
        return out

    def start(self, now_ms: int, watermark: int = 0) -> int:
        floor = minute_of(now_ms)
        if watermark and watermark + MINUTE > floor:
            floor = watermark + MINUTE
        self.builder.closed_before = floor
        self.builder.now_ms = now_ms
        for exchange in EXCHANGES:
            self.exchange_emitted[exchange] = floor - MINUTE
            self.final[exchange] = floor
        return floor

    def set_segments(self, segments: Iterable[str]) -> None:
        before = {exchange for exchange, found in self.exchange_segments.items() if found}
        self.segments = set(segments)
        self.exchange_segments = {
            exchange: tuple(sorted(s for s in self.segments if SEGMENT_EXCHANGE.get(s) == exchange))
            for exchange in EXCHANGES
        }
        for exchange, found in self.exchange_segments.items():
            if found and exchange not in before:
                done = self._done(exchange) - MINUTE
                if done > self.exchange_emitted[exchange]:
                    self.exchange_emitted[exchange] = done

    def in_session(self, minute: int, exchange: str | None = None) -> bool:
        sessions = self.sessions
        segments = self.segments if exchange is None else self.exchange_segments[exchange]
        return any(sessions.contains(segment, minute) for segment in segments)

    def expected(self, minute: int, exchange: str) -> tuple[str, ...]:
        return tuple(e for e in EXCHANGES if e == exchange or self.in_session(minute, e))

    def ingest(self, feed: str, epoch: int, ticks: list[Tick], now_ms: int) -> Result:
        result = Result()
        builder = self.builder
        if builder.now_ms is None or now_ms > builder.now_ms:
            builder.now_ms = now_ms
        stamps = self.stamps
        stamp = (feed, epoch)
        on_tick = builder.on_tick
        for tick in ticks:
            key = tick.key
            found = stamps.get(key)
            if found != stamp:
                stamps[key] = stamp
                if found is None or found[1] is not None or found[0] != feed:
                    builder.reset_baseline(key)
            on_tick(tick, result, stamp)
        reach = builder.reach
        if reach:
            gates = self.gates
            for exchange, at in reach.items():
                deadline = gates[exchange].saw(feed, at, now_ms)
                if deadline is not None and (not result.deadline or deadline < result.deadline):
                    result.deadline = deadline
            reach.clear()
        self._settle(now_ms, result)
        return result

    def advance(self, now_ms: int) -> Result:
        result = Result()
        builder = self.builder
        if builder.now_ms is None or now_ms > builder.now_ms:
            builder.now_ms = now_ms
        self._settle(now_ms, result)
        return result

    def drain(self, now_ms: int, budget: int | None = None) -> Result:
        result = Result()
        self._work(budget or self.slice_size or NEVER, now_ms, result)
        return result

    def next_wake(self, now_ms: int) -> int:
        builder = self.builder
        wake = min(gate.next_wake(builder.closed(exchange), now_ms) for exchange, gate in self.gates.items())
        if builder.held and builder.held_until < wake:
            wake = builder.held_until
        return wake

    def switch(self, key: str, feed: str, now_ms: int) -> Result:
        result = Result()
        if feed:
            self.stamps[key] = (feed, None)
            self.builder.carry(key)
        else:
            self.stamps.pop(key, None)
            self.builder.reset_baseline(key)
            self.builder.forget(key)
        return result

    def stop(self, now_ms: int) -> Result:
        result = Result()
        builder = self.builder
        boundary = minute_of(now_ms)
        for exchange in EXCHANGES:
            if boundary > builder.closed(exchange):
                builder.exchange_closed[exchange] = boundary
                self.jobs.append(Job(exchange, boundary, BY_STOP, list(builder.by_exchange[exchange])))
        self._work(NEVER, now_ms, result)
        return result

    def _settle(self, now_ms: int, result: Result) -> None:
        builder = self.builder
        builder.release(now_ms, result)
        for exchange, gate in self.gates.items():
            gate.ready(now_ms)
            closed = builder.closed(exchange)
            boundary, by = gate.due(closed, now_ms)
            if boundary <= closed:
                continue
            builder.exchange_closed[exchange] = boundary
            keys = list(builder.by_exchange[exchange])
            self.jobs.append(Job(exchange, boundary, by, keys, first=gate.first if by == BY_CROSSING else ""))
        self._work(self.slice_size or NEVER, now_ms, result)

    def _work(self, budget: int, now_ms: int, result: Result) -> None:
        jobs = self.jobs
        builder = self.builder
        states = builder.states
        close = builder._close
        while jobs and budget > 0:
            job = jobs[0]
            keys = job.keys
            index = job.index
            end = min(len(keys), index + budget)
            boundary = job.boundary
            by = job.by
            while index < end:
                key = keys[index]
                index += 1
                state = states[key]
                candle = state.candle
                while candle is not None and candle.minute < boundary:
                    close(state, key, result, by)
                    candle = state.candle
            budget -= end - job.index
            job.index = index
            if index < len(keys):
                break
            jobs.popleft()
            exchange = job.exchange
            if exchange in TRADE_CANDLES:
                builder.fill(exchange, boundary, result, by)
            if boundary > self.final[exchange]:
                self.final[exchange] = boundary
            if self._record(exchange, boundary, now_ms, by, job.first) and by != BY_STOP:
                if by == BY_FALLBACK:
                    self.counters.closes_by_fallback += 1
                elif by == BY_CLOCK:
                    self.counters.closes_by_clock += 1
                else:
                    self.counters.closes_by_crossing += 1
        self._minutes(result)

    def _record(self, exchange: str, boundary: int, now_ms: int, by: int, first: str = "") -> bool:
        counts = [0] * len(REASONS)
        for minute, bucket in self.builder.pending[exchange].items():
            if minute < boundary:
                for index, count in enumerate(bucket.counts):
                    counts[index] += count
                    bucket.counts[index] = 0
        if not self.exchange_segments[exchange] and not any(counts):
            return False
        totals = self.close_totals[exchange]
        for index, count in enumerate(counts):
            totals[index] += count
        record = {
            "minute": boundary - MINUTE,
            "after_ms": now_ms - boundary,
            "by": REASONS[by],
            **dict(zip(REASONS, counts, strict=True)),
        }
        if first:
            record["first"] = first
        self.minute_closes[exchange].appendleft(record)
        return True

    def _done(self, exchange: str) -> int:
        found = self.final[exchange]
        closed = self.builder.closed_before
        return found if found > closed else closed

    def _minutes(self, result: Result) -> None:
        pending = self.builder.pending
        counters = self.counters
        for exchange in EXCHANGES:
            limit = self._done(exchange) - MINUTE
            emitted = self.exchange_emitted[exchange]
            if limit <= emitted:
                continue
            waiting = pending[exchange]
            minute = emitted + MINUTE if emitted else limit
            while minute <= limit:
                bucket = waiting.pop(minute, None)
                if bucket is not None or self.in_session(minute, exchange):
                    candles = bucket.candles if bucket is not None else []
                    result.exchange_minutes.append(
                        (exchange, minute, candles, self.expected(minute, exchange))
                    )
                    counters.exchange_events += 1
                minute += MINUTE
            self.exchange_emitted[exchange] = limit
