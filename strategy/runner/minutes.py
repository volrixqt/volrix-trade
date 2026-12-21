from __future__ import annotations

import queue
from concurrent.futures import Future
from datetime import datetime
from typing import Any

from core.marketdata.codec import CodecError, MinuteReady, decode_minute
from core.marketdata.store import MINUTE_MARK, pending_key
from core.marketdata.ticks import SEGMENT_EXCHANGE
from core.strategies.controls import controls_key
from strategy.models.minute import MinuteWork
from strategy.runner.times import MINUTE_MS, candle_iso, naive_ist

STALE_MS = 120_000


def cancel_sync(work: MinuteWork | None) -> None:
    if work is not None and work.sync is not None:
        work.sync.cancel()


class MinuteLoopMixin:
    def read_minute(self, payload: bytes, headers: dict[str, str] | None) -> MinuteReady | None:
        try:
            return decode_minute(payload, headers)
        except CodecError as exc:
            self.queue.put(("bad_minute", str(exc)))
            return None

    def on_minute_message(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        arrived = int(self.clock() * 1000)
        event = self.read_minute(payload, headers)
        if (
            self.stop_requested
            or event is None
            or event.exchange != self.exchange
            or event.minute <= self.last_received
        ):
            return
        refresh = self.last_received > self.last_minute
        self.last_received = event.minute
        sync = self.legs.start_sync() if self.wants_sync(event.minute) else None
        self.queue.put(("minute", MinuteWork(event, sync, refresh, arrived)))

    def wants_sync(self, minute_ms: int) -> bool:
        if naive_ist(minute_ms).date() != self.day:
            return True
        strategy = getattr(self, "strategy", None)
        if strategy is None:
            return True
        return bool(self.day_ok and (getattr(strategy, "_run", True) or getattr(strategy, "position", None)))

    def on_side_minute(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        event = self.read_minute(payload, headers)
        if event is not None and event.exchange in self.side_exchanges:
            self.queue.put(("side", event))

    def on_calendar_message(self, _payload: bytes, _headers: dict[str, str] | None = None) -> None:
        self.queue.put(("calendar", None))

    def run_forever(self) -> None:
        while not self.stop_requested:
            self.step(0.5)

    def step(self, timeout: float = 0.5) -> None:
        self.collect(0 if self.pending else timeout)
        if self.stop_requested:
            return
        if not self.pending:
            self.idle()
            return
        minute = min(self.pending)
        candle = naive_ist(minute)
        sides = self.side_minutes.get(minute, {})
        required = {
            SEGMENT_EXCHANGE[segment] for segment in self.side_segments if self.in_session(candle, segment)
        }
        missing = required - sides.keys()
        if missing and self.in_session(candle) and not self.too_old(minute):
            if not any(self.side_latest.get(exchange, 0) > minute for exchange in missing):
                self.collect(timeout)
                return
            self.events.log(
                f"Skipped the {candle:%H:%M} minute: no ready event from {', '.join(sorted(missing))}.",
                "warning",
            )
            cancel_sync(self.pending.pop(minute))
            self.side_minutes.pop(minute, None)
            self.last_minute = minute
            return
        work = self.pending.pop(minute)
        self.side_minutes.pop(minute, None)
        try:
            self.process_minute(minute, work, sides)
        finally:
            cancel_sync(work)
            self.last_minute = minute

    def collect(self, timeout: float) -> None:
        while True:
            try:
                kind, payload = self.queue.get(timeout=timeout) if timeout else self.queue.get_nowait()
            except queue.Empty:
                return
            timeout = 0
            if kind == "minute":
                self.pending[payload.event.minute] = payload
            elif kind == "side":
                event = payload
                if event.minute <= self.last_minute or self.too_old(event.minute):
                    continue
                self.side_latest[event.exchange] = max(event.minute, self.side_latest.get(event.exchange, 0))
                self.side_minutes.setdefault(event.minute, {})[event.exchange] = event.greeks_included
                if event.minute in self.pending:
                    self.resync(self.pending[event.minute])
                for old in [m for m in self.side_minutes if m <= self.last_minute or self.too_old(m)]:
                    del self.side_minutes[old]
            elif kind == "bad_minute":
                self.events.log(f"Ignored a malformed minute message ({payload}).", "warning")
            elif kind == "calendar":
                self.reload_calendar()
            elif kind == "stop":
                self.stop_requested = True

    def resync(self, work: MinuteWork) -> None:
        if work.sync is None:
            return
        work.sync.cancel()
        try:
            work.sync = self.legs.start_sync()
        except Exception:
            work.sync = None
            work.refresh = True

    def too_old(self, minute_ms: int) -> bool:
        return self.clock() * 1000 - (minute_ms + MINUTE_MS) > STALE_MS

    def process_minute(
        self, minute_ms: int, work: MinuteWork | None = None, sides: dict[str, bool] | None = None
    ) -> None:
        self.started_ms = int(self.clock() * 1000)
        self.stages = []
        self.last_seen = self.clock()
        self.no_data_warned = False
        candle = naive_ist(minute_ms)
        if self.too_old(minute_ms):
            age = int(self.clock() - minute_ms / 1000 - 60)
            self.events.log(
                f"Skipped the {candle:%H:%M} minute: it was {age} s old when its turn came.", "warning"
            )
            return
        if not self.in_session(candle):
            return
        reads = None
        if work is not None and candle.date() == self.day and self.day_ok:
            reads = self.minute_reads(candle)
        problem = self.unread_minute(minute_ms, reads) if work is not None else None
        if problem:
            self.events.log(
                f"Skipped the {candle:%H:%M} minute: {problem}. No decisions on candles that may be stale.",
                "error",
            )
            return
        self.candle = candle
        if work is not None:
            included = {**(sides or {}), self.exchange: work.event.greeks_included}
            for name, handler in self.data_handlers.items():
                exchange = SEGMENT_EXCHANGE.get(self.handler_segments[name], "NSE")
                handler.set_minute_ready(minute_ms, included.get(exchange, False))
        sync = work.sync if work is not None else None
        label = f"the {candle:%H:%M} minute"
        if candle.date() != self.day:
            previous_day, self.day = self.day, candle.date()
            self.guarded("Setting the day", self.data.set_day, self.day)
            if not self.begin_day(self.day, label, sync, work is not None and work.refresh):
                self.day = previous_day
                return
            sync = None
        if not self.day_ok:
            return
        if not self.backfill_ready(candle, reads):
            return
        self.refresh_controls(reads)
        self.run_minute(candle, minute_ms, label, sync, work)

    def minute_reads(self, candle: datetime) -> dict[str, Any] | None:
        pipeline = getattr(self.redis, "pipeline", None) if self.redis is not None else None
        if not callable(pipeline):
            return None
        try:
            pipe = pipeline(transaction=False)
            pipe.get(MINUTE_MARK)
            pipe.hgetall(pending_key(candle.date()))
            pipe.hgetall(controls_key(self.strategy_id))
            mark, pending, controls = pipe.execute()
        except Exception:
            return None
        return {"mark": mark, "pending": pending, "controls": controls}

    def unread_minute(self, minute_ms: int, reads: dict[str, Any] | None = None) -> str | None:
        if self.redis is None:
            return None
        failure = ""
        for attempt in range(2):
            try:
                raw = reads["mark"] if reads is not None and not attempt else self.redis.get(MINUTE_MARK)
            except Exception as exc:
                failure = type(exc).__name__
                continue
            try:
                stored = int(raw) if raw else None
            except (TypeError, ValueError):
                stored = None
            if stored is not None and stored < minute_ms:
                return f"Redis holds closed minutes only up to {naive_ist(stored):%H:%M}"
            return None
        return f"Redis didn't answer ({failure})"

    def read_errors(self) -> int:
        return sum(int(getattr(handler, "_read_errors", 0) or 0) for handler in self.data_handlers.values())

    def run_minute(
        self,
        candle: datetime,
        minute_ms: int,
        label: str,
        sync: Future | None = None,
        work: MinuteWork | None = None,
    ) -> None:
        strategy = self.strategy
        if not (strategy._run or (strategy.intraday and strategy.position)):
            self.guarded("Setting the clock", self.data.set_clock, candle)
            self.mark_finished()
            return
        if self.params.get("wait_for_greeks") and work is not None and not work.event.greeks_included:
            self.events.log(
                f"Greeks for {candle:%H:%M} weren't in the minute message; "
                "they're read from Redis once the stream stores them."
            )
        self.guarded("Setting the clock", self.data.set_clock, candle)
        if self.prepared_day != candle.date():
            self.prepared_day = None
        refresh = sync is not None and work is not None and work.refresh
        with self.stage("sync"):
            snapshots = self.sync_snapshots(label, sync, refresh)
        if snapshots is None:
            return
        errors = self.read_errors()
        self.close_intraday(candle)
        callbacks = self.delta or not self.last_session_minute(candle)
        if strategy._run and callbacks:
            with self.stage("runLeg"):
                self.guarded("runLeg", strategy.runLeg, newday=self.newday and not self.delta)
        if strategy._run and callbacks and self.delta:
            self.guarded("close_expired_positions", strategy.close_expired_positions)
        if strategy._run and callbacks:
            with self.stage("minTrigger"):
                self.guarded("minTrigger()", getattr(strategy, "_run_min_trigger", None) or strategy.minTrigger)
        if strategy._run and callbacks and self.closes_timeframe(candle):
            with self.stage("onCandleClose"):
                self.guarded("onCandleClose()", strategy.runOnCandleClose)
        if self.delta:
            self.close_delta_day(candle)
        if self.read_errors() != errors:
            self.events.log(
                f"A Redis read failed while {label} ran: a value read then may be the previous minute's. "
                "Check what the strategy did in this minute.",
                "error",
            )
        self.newday = False
        self.minutes_processed += 1
        timing = self.timing(minute_ms, work)
        self.save_variables()
        if strategy._run:
            self.set_state("running", last_candle=candle_iso(candle), timing=timing)
        else:
            self.mark_finished(candle_iso(candle))
        self.events.flush()

    def timing(self, minute_ms: int, work: MinuteWork | None = None) -> dict[str, Any]:
        boundary = minute_ms + MINUTE_MS
        out: dict[str, Any] = {"minute": minute_ms}
        if work is not None and work.arrived is not None:
            out["received_ms"] = work.arrived - boundary
        if self.started_ms:
            out["started_ms"] = self.started_ms - boundary
        if self.stages:
            out["stages"] = [[name, began - boundary, took] for name, began, took in self.stages]
        out["done_ms"] = int(self.clock() * 1000) - boundary
        take = getattr(self.legs, "take_timings", None)
        calls = [call for call in take() if call[1] >= boundary] if callable(take) else []
        if calls:
            out["legs"] = [[op, sent - boundary, took] for op, sent, took in calls]
        return out

    def mark_finished(self, last_candle: str | None = None) -> None:
        if self.cutoff_day is not None and self.cutoff_day == self.day:
            message = "Squared off at the intraday cutoff; starts again on the next trading day."
        else:
            message = "The strategy called finish(); it starts again on the next trading day."
        self.set_state("finished", message, last_candle)
