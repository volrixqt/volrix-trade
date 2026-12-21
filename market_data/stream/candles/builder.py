from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from core.marketdata.ticks import CALENDAR_SEGMENT, EXCHANGES, SEGMENT_EXCHANGE, Candle, Tick, split_key

from ..config.candles import AHEAD_MS, CARRY_WAIT_MS, ROUND_THE_CLOCK, TRADE_CANDLES
from .clock import DAY_MS, IST_OFFSET_MS, MINUTE, SessionClock, ist_date, minute_of, trading_day
from .rules import BY_FALLBACK, BY_STOP, BY_TICK, NEVER, REASONS, _earlier


@dataclass(slots=True)
class DeltaVolume:
    source: tuple[str, int] | None = None
    offset: int = 0
    recent: OrderedDict = field(default_factory=OrderedDict)

    @staticmethod
    def identity(tick: Tick) -> tuple:
        return (tick.seq if tick.seq is not None else tick.ltt or tick.ts, tick.ltp, tick.ltq)

    def duplicate(self, tick: Tick, source: tuple[str, int]) -> bool:
        previous = self.recent.get(self.identity(tick))
        return previous is not None and (previous[0] != source or previous[1] == tick.volume)

    def increment(self, tick: Tick, source: tuple[str, int], total: int) -> int:
        raw = tick.volume
        size = min(tick.ltq or 0, raw)
        if source != self.source or not size:
            self.source = source
            self.offset = total - raw + size
        if not size:
            return 0
        recent = self.recent
        if self.duplicate(tick, source):
            self.offset = total - raw
            return 0
        identity = self.identity(tick)
        recent[identity] = (source, raw, tick.recv_ts)
        recent.move_to_end(identity)
        while recent and next(iter(recent.values()))[2] < tick.recv_ts - 60_000:
            recent.popitem(last=False)
        change = size if tick.seq is not None else max(0, raw + self.offset - total)
        self.offset = total + change - raw
        return change


@dataclass(slots=True)
class KeyState:
    segment: str
    exchange: str = ""
    total: int | None = None
    volume_rose: bool = False
    untraded: bool = False
    volume_day: int = -1
    reanchor: bool = False
    base: int | None = None
    end_total: int | None = None
    early_total: int | None = None
    oi: int | None = None
    candle: Candle | None = None
    early: Candle | None = None
    late_volume: int | None = None
    at: int = 0
    early_at: int = 0
    last: Candle | None = None
    seen_at: int = 0
    session_minute: int = -1
    session_version: int = -1
    session: int = 0
    carry: bool = False
    carry_since: int = 0
    trades_only: bool = False
    all_day: bool = False
    open_at: int = 0
    traded_day: int = -1
    open_seq: int | None = None
    close_seq: int | None = None
    early_open_at: int = 0
    early_open_seq: int | None = None
    early_close_seq: int | None = None
    delta: DeltaVolume | None = None
    oi_history: dict[int, tuple[int, int]] | None = None

    def interest(self, minute: int) -> int | None:
        if not self.oi_history:
            return self.oi
        found = max((m for m in self.oi_history if m <= minute), default=None)
        return self.oi_history[found][1] if found is not None else None

    def set_interest(self, at: int, oi: int) -> None:
        if self.trades_only:
            if self.oi_history is None:
                self.oi_history = {}
            minute = minute_of(at)
            old = self.oi_history.get(minute)
            if old is not None and old[0] > at:
                return
            self.oi_history[minute] = (at, oi)
            if len(self.oi_history) > 4:
                del self.oi_history[min(self.oi_history)]
            if minute < max(self.oi_history):
                return
        self.oi = oi


@dataclass
class BuilderStats:
    ticks: int = 0
    trades: int = 0
    baselines: int = 0
    late: int = 0
    amended: int = 0
    out_of_session: int = 0
    out_of_order: int = 0
    old_day: int = 0
    candles: int = 0
    carried: int = 0
    carry_behind: int = 0
    carry_reset: int = 0
    rebased: int = 0
    stale_volume: int = 0
    filled: int = 0


@dataclass
class Result:
    closed: list[Candle] = field(default_factory=list)
    amended: dict[str, Candle] = field(default_factory=dict)
    exchange_minutes: list[tuple[str, int, list[Candle], tuple[str, ...]]] = field(default_factory=list)
    deadline: int = 0


@dataclass(slots=True)
class Bucket:
    candles: list[Candle] = field(default_factory=list)
    counts: list[int] = field(default_factory=lambda: [0] * len(REASONS))


class CandleBuilder:
    def __init__(
        self,
        sessions: SessionClock,
        *,
        on_late: Callable[[Tick, int], None] | None = None,
    ) -> None:
        self.sessions = sessions
        self.states: dict[str, KeyState] = {}
        self.by_exchange: dict[str, set[str]] = {exchange: set() for exchange in EXCHANGES}
        self.closed_before = 0
        self.exchange_closed: dict[str, int] = {}
        self.now_ms: int | None = None
        self.held: set[str] = set()
        self.held_until = NEVER
        self.pending: dict[str, dict[int, Bucket]] = {exchange: {} for exchange in EXCHANGES}
        self.reach: dict[str, int] = {}
        self.fills: dict[str, set[str]] = {exchange: set() for exchange in TRADE_CANDLES}
        self.stats = BuilderStats()
        self.on_late = on_late

    @property
    def running(self) -> set[str]:
        return set().union(*self.by_exchange.values())

    def count_running(self) -> int:
        return sum(len(keys) for keys in self.by_exchange.values())

    def state(self, key: str) -> KeyState:
        found = self.states.get(key)
        if found is None:
            segment, _ = split_key(key)
            exchange = SEGMENT_EXCHANGE[segment]
            found = self.states[key] = KeyState(
                CALENDAR_SEGMENT[segment],
                exchange,
                trades_only=exchange in TRADE_CANDLES,
                all_day=exchange in ROUND_THE_CLOCK,
            )
        return found

    def closed(self, exchange: str) -> int:
        found = self.exchange_closed.get(exchange, 0)
        return found if found > self.closed_before else self.closed_before

    def reset_baseline(self, key: str) -> None:
        found = self.states.get(key)
        if found is not None:
            if found.trades_only:
                if found.delta is not None:
                    found.delta.source = None
                return
            found.total = None
            found.volume_rose = False
            found.untraded = False
            found.reanchor = True
            found.oi = None
            found.carry = False

    def forget(self, key: str) -> None:
        state = self.states.get(key)
        if state is not None:
            state.traded_day = -1
            state.delta = None
            state.oi = state.oi_history = None
        for keys in self.fills.values():
            keys.discard(key)

    def resume(self, key: str, last: Candle, through: int, oi: bool = True) -> list[Candle] | None:
        state = self.state(key)
        day = trading_day(last.minute)
        if not state.trades_only or state.traded_day == day or state.candle is not None:
            return None
        if trading_day(through) != day:
            return None
        if state.last is not None and state.last.minute > last.minute:
            return None
        if oi and last.oi is not None and state.interest(last.minute) is None:
            state.set_interest(last.minute, last.oi)
        price = last.close
        flats = [
            Candle(
                key,
                minute,
                price,
                price,
                price,
                price,
                0,
                state.interest(minute) if oi else None,
                0,
                last.source,
                True,
            )
            for minute in range(last.minute + MINUTE, through + MINUTE, MINUTE)
        ]
        state.last = flats[-1] if flats else last
        state.traded_day = day
        self.fills[state.exchange].add(key)
        return flats

    def unresume(self, key: str, last: Candle | None, traded_day: int) -> None:
        state = self.state(key)
        state.last, state.traded_day = last, traded_day
        self.fills[state.exchange].discard(key)

    def fill(self, exchange: str, boundary: int, result: Result, by: int) -> None:
        keys = self.fills.get(exchange)
        if not keys:
            return
        states = self.states
        waiting = self.pending[exchange]
        for key in keys:
            state = states[key]
            if state.candle is not None and state.candle.minute < boundary:
                continue
            last = state.last
            if last is None:
                continue
            minute = last.minute + MINUTE
            price = last.close
            while minute < boundary and (state.candle is None or minute < state.candle.minute):
                if trading_day(minute) != state.traded_day:
                    break
                candle = Candle(
                    key, minute, price, price, price, price, 0, state.interest(minute), 0, last.source, True
                )
                state.last = candle
                bucket = waiting.get(minute)
                if bucket is None:
                    bucket = waiting[minute] = Bucket()
                bucket.candles.append(candle)
                bucket.counts[by] += 1
                result.closed.append(candle)
                self.stats.filled += 1
                self.stats.candles += 1
                minute += MINUTE

    def carry(self, key: str) -> None:
        found = self.states.get(key)
        if found is not None:
            if found.trades_only:
                return
            found.oi = None
            found.carry = found.total is not None
            found.carry_since = 0

    def clear_oi(self) -> None:
        for state in self.states.values():
            state.oi = state.oi_history = None
            for candle in (state.candle, state.early):
                if candle is not None:
                    candle.oi = None

    def advance(self, now_ms: int, result: Result | None = None, by: int = BY_FALLBACK) -> Result:
        result = result if result is not None else Result()
        if self.now_ms is not None and now_ms > self.now_ms:
            self.now_ms = now_ms
        boundary = minute_of(now_ms)
        if boundary <= self.closed_before:
            return result
        self.closed_before = boundary
        states = self.states
        for keys in self.by_exchange.values():
            for key in list(keys):
                state = states[key]
                while state.candle is not None and state.candle.minute < boundary:
                    self._close(state, key, result, by)
        return result

    def release(self, now_ms: int, result: Result) -> None:
        if not self.held or now_ms < self.held_until:
            return
        states = self.states
        soonest = NEVER
        for key in list(self.held):
            state = states[key]
            end = state.candle.minute + MINUTE
            if end <= now_ms:
                self._close(state, key, result, BY_TICK)
            elif end < soonest:
                soonest = end
        self.held_until = soonest

    def _close(self, state: KeyState, key: str, result: Result, by: int) -> None:
        candle = state.candle
        if state.end_total is not None:
            state.base = state.end_total
        state.end_total = state.early_total
        state.early_total = None
        state.last = candle
        state.open_seq = state.close_seq = None
        early = state.early
        state.candle = early
        if early is None:
            self.by_exchange[state.exchange].discard(key)
            state.at = 0
        else:
            state.early = None
            state.at = state.early_at
            state.open_at = state.early_open_at
            state.open_seq = state.early_open_seq
            state.close_seq = state.early_close_seq
            state.early_at = 0
            self.held.discard(key)
            if state.end_total is not None and state.base is not None:
                early.volume = max(0, state.end_total - state.base)
        candle.final = True
        self.stats.candles += 1
        waiting = self.pending[state.exchange]
        bucket = waiting.get(candle.minute)
        if bucket is None:
            bucket = waiting[candle.minute] = Bucket()
        bucket.candles.append(candle)
        bucket.counts[by] += 1
        result.closed.append(candle)

    def _carried(self, state: KeyState, volume: int, last: int, at: int) -> int:
        if volume >= last:
            if volume - last <= last // 2:
                state.carry = False
                self.stats.carried += 1
                return 1
        elif volume * 2 >= last:
            if not state.carry_since:
                state.carry_since = at
            if at - state.carry_since <= CARRY_WAIT_MS:
                self.stats.carry_behind += 1
                return 0
        state.carry = False
        self.stats.carry_reset += 1
        return -1

    def _anchor(self, state: KeyState, total: int) -> None:
        candle = state.candle
        kept = candle.volume if candle is not None else 0
        state.base = total - kept
        state.total = total
        if candle is not None:
            state.end_total = total

    def _count(self, state: KeyState, candle: Candle, volume: int) -> None:
        state.end_total = volume
        base = self._base(state, candle.minute)
        if base is not None:
            candle.volume = max(0, volume - base)

    def _base(self, state: KeyState, minute: int) -> int | None:
        if state.base is None and state.total is not None:
            windows = () if state.all_day else self.sessions.windows(state.segment, ist_date(minute))
            state.base = 0 if windows and minute == windows[0][0] else state.total
        return state.base

    def on_tick(self, tick: Tick, result: Result, source: tuple[str, int] | None = None) -> None:
        stats = self.stats
        stats.ticks += 1
        recv = tick.recv_ts
        stamp = tick.ts or tick.ltt
        at = stamp or recv
        if at > recv + AHEAD_MS:
            at = recv
        day = (at + IST_OFFSET_MS) // DAY_MS
        key = tick.key
        state = self.states.get(key)
        if state is None:
            state = self.state(key)
        if day < (recv + IST_OFFSET_MS) // DAY_MS and not state.all_day:
            stats.old_day += 1
            return
        exchange = state.exchange
        if stamp:
            reach = self.reach
            if at > reach.get(exchange, 0):
                reach[exchange] = at
        if at > state.seen_at:
            state.seen_at = at
        volume = tick.volume
        minute = at - at % MINUTE
        traded = volume is None
        counted = False
        rebased_open = False
        if tick.oi_only:
            self._quote(state, tick, minute, at)
            return
        increment = 0
        if volume is not None and state.trades_only:
            if state.delta is None:
                state.delta = DeltaVolume()
                state.total = 0
                stats.baselines += 1
            increment = state.delta.increment(tick, source or (tick.source, 0), state.total)
            state.total += increment
            traded = increment > 0
        elif volume is not None:
            if day != state.volume_day and not state.all_day:
                state.volume_day = day
                state.total = state.base = None
                state.end_total = state.early_total = None
                state.volume_rose = state.untraded = state.carry = state.reanchor = False
                state.late_volume = None
            ltt = tick.ltt
            if ltt and not state.all_day and (ltt + IST_OFFSET_MS) // DAY_MS < day:
                stats.stale_volume += 1
                if state.total is None and not state.reanchor:
                    state.untraded = True
            elif state.total is None:
                stats.baselines += 1
                if state.reanchor:
                    state.reanchor = False
                    state.untraded = False
                    self._anchor(state, volume)
                else:
                    state.total = volume
                    untraded = state.untraded
                    state.untraded = False
                    if not state.all_day:
                        if untraded:
                            state.base = 0
                            traded = volume > 0
                        elif volume > 0:
                            windows = self.sessions.windows(state.segment, ist_date(minute))
                            traded = bool(windows and minute == windows[0][0])
                counted = True
            elif state.carry:
                found = self._carried(state, volume, state.total, at)
                if found > 0:
                    traded = volume > state.total
                    state.total = volume
                    counted = True
                elif found < 0:
                    self._anchor(state, volume)
                    counted = True
            elif volume < state.total:
                if state.volume_rose:
                    stats.out_of_order += 1
                else:
                    stats.rebased += 1
                    state.total = volume
                    windows = self.sessions.windows(state.segment, ist_date(minute))
                    if windows and minute == windows[0][0]:
                        state.base = 0
                        state.end_total = volume
                        traded = volume > 0
                        rebased_open = True
                    else:
                        self._anchor(state, volume)
                    counted = True
            else:
                traded = volume > state.total
                if traded:
                    state.volume_rose = True
                state.total = volume
                counted = True
        if not traded and state.trades_only:
            if counted and state.base is None and state.candle is None:
                state.base = state.total
            self._quote(state, tick, minute, at)
            return
        candle = state.candle
        closed = self.closed_before
        found = self.exchange_closed.get(exchange, 0)
        if found > closed:
            closed = found
        if candle is not None:
            if minute < candle.minute:
                self._late(state, tick, minute, traded)
                return
        elif minute < closed:
            self._late(state, tick, minute, traded)
            return
        if tick.oi is not None:
            state.set_interest(at, tick.oi)
        if candle is not None and minute > candle.minute:
            now = self.now_ms
            while candle is not None and minute > candle.minute:
                if now is not None and now < candle.minute + MINUTE:
                    break
                self._close(state, key, result, BY_TICK)
                candle = state.candle
            if candle is None and minute < closed:
                self._late(state, tick, minute, traded)
                return
        if state.session_minute != minute or state.session_version != self.sessions.version:
            state.session_minute = minute
            state.session_version = self.sessions.version
            state.session = self.sessions.minute_state(state.segment, minute)
        inside = state.session if state.session >= 0 else self.sessions.contains(state.segment, at)
        if not inside:
            if traded:
                stats.out_of_session += 1
            if counted:
                state.base = state.total
            return
        if traded:
            stats.trades += 1
            if state.trades_only:
                state.traded_day = day
                self.fills[exchange].add(key)
        price = tick.ltp
        if candle is not None and minute > candle.minute:
            target = state.early
            if target is None:
                target = state.early = Candle(
                    key, minute, price, price, price, price, 0, state.interest(minute), 0, tick.source
                )
                state.early_at = state.early_open_at = at
                state.early_open_seq = state.early_close_seq = tick.seq
                self.held.add(key)
                end = candle.minute + MINUTE
                if end < self.held_until:
                    self.held_until = end
            elif target.minute != minute:
                stats.late += 1
                return
            elif rebased_open or (traded and target.ticks == 0):
                target.open = target.high = target.low = target.close = price
                target.ticks = 0
                state.early_at = state.early_open_at = at
                state.early_open_seq = state.early_close_seq = tick.seq
                target.source = tick.source
            elif traded:
                if state.trades_only:
                    if at < state.early_open_at or (
                        at == state.early_open_at and _earlier(tick.seq, state.early_open_seq)
                    ):
                        target.open = price
                        state.early_open_at = at
                        state.early_open_seq = tick.seq
                    if at < state.early_at or (
                        at == state.early_at and _earlier(tick.seq, state.early_close_seq)
                    ):
                        price_for_close = target.close
                    else:
                        price_for_close = price
                        state.early_close_seq = tick.seq
                else:
                    price_for_close = price
                if at > state.early_at:
                    state.early_at = at
                if price > target.high:
                    target.high = price
                elif price < target.low:
                    target.low = price
                target.close = price_for_close
                target.source = tick.source
            elif target.ticks == 0 and counted:
                target.open = target.high = target.low = target.close = price
                if at > state.early_at:
                    state.early_at = at
                target.source = tick.source
            if counted:
                state.early_total = volume
                running = state.end_total if state.end_total is not None else self._base(state, candle.minute)
                if running is not None:
                    target.volume = max(0, volume - running)
            candle = target
        elif candle is None:
            candle = state.candle = Candle(
                key, minute, price, price, price, price, 0, state.interest(minute), 0, tick.source
            )
            state.at = state.open_at = at
            state.open_seq = state.close_seq = tick.seq
            self.by_exchange[exchange].add(key)
        elif rebased_open or (traded and candle.ticks == 0):
            candle.open = candle.high = candle.low = candle.close = price
            candle.ticks = 0
            state.at = state.open_at = at
            state.open_seq = state.close_seq = tick.seq
            candle.source = tick.source
        elif traded:
            latest = state.at
            if at > latest:
                state.at = at
            if price > candle.high:
                candle.high = price
            elif price < candle.low:
                candle.low = price
            if state.trades_only:
                if at < state.open_at or (at == state.open_at and _earlier(tick.seq, state.open_seq)):
                    candle.open = price
                    state.open_at = at
                    state.open_seq = tick.seq
                if at < latest or (at == latest and _earlier(tick.seq, state.close_seq)):
                    price = candle.close
                else:
                    state.close_seq = tick.seq
            candle.close = price
            candle.source = tick.source
        elif candle.ticks == 0 and counted:
            candle.open = candle.high = candle.low = candle.close = price
            if at > state.at:
                state.at = at
            candle.source = tick.source
        if counted and candle is state.candle:
            self._count(state, candle, volume)
        if traded:
            candle.ticks += 1
        if increment:
            candle.volume += increment
        if state.oi is not None:
            candle.oi = state.interest(minute)

    def _quote(self, state: KeyState, tick: Tick, minute: int, at: int) -> None:
        oi = tick.oi
        if oi is None:
            return
        state.set_interest(at, oi)
        for candle in (state.candle, state.early):
            if candle is not None and candle.minute == minute:
                candle.oi = state.interest(minute)

    def _late(self, state: KeyState, tick: Tick, minute: int, traded: bool) -> None:
        if tick.oi is not None:
            state.set_interest(tick.ts or tick.ltt or tick.recv_ts, tick.oi)
        if not traded:
            return
        volume = tick.volume
        if volume is None or volume != state.late_volume:
            state.late_volume = volume
            self.stats.late += 1
            if self.on_late is not None:
                self.on_late(tick, minute)

    def flush(self, result: Result | None = None) -> Result:
        result = result if result is not None else Result()
        for keys in self.by_exchange.values():
            for key in list(keys):
                state = self.states[key]
                while state.candle is not None:
                    self._close(state, key, result, BY_STOP)
        return result
