from __future__ import annotations

import queue
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

from core.marketdata.ticks import SEGMENT_EXCHANGE
from core.scheduling.market_calendar import IST, Calendar
from strategy.database.variables import Variables, created_day
from strategy.models.minute import MinuteWork
from strategy.nats.events import Events
from strategy.runner.backfill import BackfillMixin
from strategy.runner.calendar import calendar_segment
from strategy.runner.closing import ClosingMixin
from strategy.runner.controls import ControlsMixin
from strategy.runner.day import DayMixin
from strategy.runner.day_ahead import DayAheadMixin
from strategy.runner.idle import IdleMixin
from strategy.runner.legs import LegSyncMixin
from strategy.runner.lifecycle import LifecycleMixin
from strategy.runner.minutes import MinuteLoopMixin
from strategy.runner.parking import ParkingMixin
from strategy.runner.reads import ReadsMixin
from strategy.runner.sessions import SessionMixin
from strategy.runner.state import StateMixin


class Runner(
    LifecycleMixin,
    StateMixin,
    MinuteLoopMixin,
    DayMixin,
    DayAheadMixin,
    SessionMixin,
    BackfillMixin,
    ReadsMixin,
    LegSyncMixin,
    ControlsMixin,
    ClosingMixin,
    IdleMixin,
    ParkingMixin,
):
    def __init__(
        self,
        run: dict[str, Any],
        params: dict[str, Any],
        *,
        transport: Any,
        events: Events,
        data: Any,
        strategy: Any,
        legs: Any,
        calendar: Calendar,
        sdk: Any,
        redis: Any = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        squareoff: Any = None,
    ) -> None:
        self.run = run
        self.strategy_id = str(run["strategy_id"])
        self.run_id = str(run["run_id"])
        self.params = params
        self.transport = transport
        self.events = events
        self.data = data
        self.strategy = strategy
        self.legs = legs
        self.calendar = calendar
        self.sdk = sdk
        self.redis = redis
        self.clock = clock
        self.monotonic = monotonic
        self.sleep = sleep
        self.squareoff = squareoff
        self.segment = calendar_segment(data, params)
        self.delta = getattr(data, "kind", None) == "delta"
        self.exchange = SEGMENT_EXCHANGE.get(self.segment, "NSE")
        self.data_handlers = getattr(data, "handlers", None) or {"": data}
        self.handler_segments = {
            name: self.segment if handler is getattr(data, "primary", data) else calendar_segment(handler, {})
            for name, handler in self.data_handlers.items()
        }
        self.side_segments = {
            segment
            for segment in self.handler_segments.values()
            if SEGMENT_EXCHANGE.get(segment, "NSE") != self.exchange
        }
        self.side_exchanges = sorted({SEGMENT_EXCHANGE[segment] for segment in self.side_segments})
        self.side_minutes: dict[int, dict[str, bool]] = {}
        self.side_latest: dict[str, int] = {}
        self.started_ms = 0
        self.stages: list[tuple[str, int, int]] = []
        self.prepared_day: date | None = None
        self.prepared_ms: int | None = None
        self.timeframe = max(1, int(getattr(data, "timeframe", None) or params.get("timeframe") or 1))
        self.queue: queue.Queue = queue.Queue()
        self.pending: dict[int, MinuteWork] = {}
        self.last_received = 0
        self.stop_requested = False
        self.stop_reason = "Stopped by the user"
        self.autorun = run.get("autorun") is not False
        self.once_day: date | None = None
        self.done = False
        self.day: date | None = None
        self.day_ok = False
        self.newday = False
        self.init_ran_at_start = False
        self.last_minute = 0
        self.last_seen = clock()
        self.candle: datetime | None = None
        self.squared_off_day: date | None = None
        self.protected_day: date | None = None
        self.cutoff_day: date | None = None
        self.stamps_key: tuple | None = None
        self.stamps: frozenset = frozenset()
        self.no_data_warned = False
        self.backfill_cleared = False
        self.backfill_seen: set[str] = set()
        self.backfill_stale: set[str] = set()
        self.backfill_waiting = False
        self.backfill_announced: set[str] = set()
        self.backfill_until: dict[str, int] = {}
        self.backfill_lost: frozenset[str] = frozenset()
        self.backfill_lost_fields: frozenset[str] = frozenset()
        self.backfill_unread: frozenset[str] = frozenset()
        self.backfill_since: datetime | None = None
        self.next_idle_check = 0.0
        self.parked_until: datetime | None = None
        self.parked_session: datetime | None = None
        self.running_since: datetime | None = None
        self.minutes_processed = 0
        self.variables = Variables(
            redis,
            self.strategy_id,
            owner=str(run.get("strategy_uid") or ""),
            created=created_day(run.get("created_at")),
        )
        self.restored: tuple[date, dict[str, Any], dict[str, Any]] | None = None
        self.last_day: date | None = None
        self.variables.remember_base(strategy, getattr(sdk, "Strategy", None))
        self.variables.leg_type = getattr(sdk, "LegHandler", None)

    @property
    def candle_label(self) -> str:
        return "start-up" if self.candle is None else self.candle.strftime("%Y-%m-%d %H:%M")

    def now_ist(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), IST)

    def request_stop(self, reason: str | None = None) -> None:
        self.stop_requested = True
        self.parked_until = None
        if reason:
            self.stop_reason = reason
        self.queue.put(("stop", None))

    def set_state(
        self,
        state: str,
        message: str | None = None,
        last_candle: str | None = None,
        timing: dict[str, Any] | None = None,
    ) -> None:
        if state == "running":
            if self.events.state != "running" or self.running_since is None:
                self.running_since = self.now_ist()
            message = message or f"Running since {self.running_since:%H:%M:%S}"
        if state == self.events.state and message == self.events.message and last_candle is None:
            return
        if timing is None:
            self.events.status(state, message, last_candle)
        else:
            self.events.status(state, message, last_candle, timing)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        began = self.clock()
        try:
            yield
        finally:
            self.stages.append((name, int(began * 1000), int((self.clock() - began) * 1000)))

    def guarded(self, label: str, func: Callable, *args: Any, **kwargs: Any) -> bool:
        try:
            func(*args, **kwargs)
            return True
        except Exception:
            self.events.log(
                f"{label} raised an error at {self.candle_label}:\n{traceback.format_exc()}",
                "error",
                keep_tail=True,
            )
            return False
