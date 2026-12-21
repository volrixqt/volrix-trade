from __future__ import annotations

from datetime import date, datetime

from strategy.runner.times import MINUTE

DATA_METHODS = (
    "set_strikeDiff",
    "set_expiries",
    "set_currentTradingDays",
    "load_day",
    "set_currentTimestamps",
    "warm_day",
)


class DayAheadMixin:
    def completed_candle(self) -> datetime | None:
        now = self.now_ist().replace(tzinfo=None)
        last = now.replace(second=0, microsecond=0) - MINUTE
        if last.date() != now.date() or not self.open_on(now.date()) or not self.in_session(last):
            return None
        return last

    def start_clock(self) -> None:
        last = self.completed_candle()
        if last is None:
            return
        self.guarded("Setting the day", self.data.set_day, last.date())
        self.guarded("Setting the clock", self.data.set_clock, last)

    def start_day_now(self) -> None:
        day = self.now_ist().date()
        if not self.open_on(day) or self.session_over(day):
            return
        last = self.completed_candle()
        if last is None and not self.day_loadable(day):
            return
        self.day = day
        self.guarded("Setting the day", self.data.set_day, day)
        if last is not None:
            self.guarded("Setting the clock", self.data.set_clock, last)
        if not self.begin_day(day, "the day start", None, False):
            self.day = None

    def prepare_next_day(self) -> None:
        day = self.now_ist().date()
        if self.prepared_day == day or (self.day is not None and self.day >= day):
            return
        if not self.open_on(day) or self.session_over(day) or not self.day_loadable(day):
            return
        began = self.clock()
        first = len(self.stages)
        self.guarded("Setting the day", self.data.set_day, day)
        self.prepare_data(day)
        del self.stages[first:]
        self.prepared_ms = int((self.clock() - began) * 1000)

    def prepare_data(self, day: date) -> None:
        if self.prepared_day == day:
            return
        with self.stage("data"):
            for handler in self.data_handlers.values():
                for name in DATA_METHODS:
                    method = getattr(handler, name, None)
                    if callable(method):
                        self.guarded(f"Preparing {day:%d %b} ({name})", method, day)
                prefetch = getattr(handler, "prefetch_earlier", None)
                if callable(prefetch):
                    self.guarded(f"Loading the earlier days for {day:%d %b}", prefetch)
        self.prepared_day = day

    def open_on(self, day: date) -> bool:
        try:
            return bool(self.calendar.day(self.segment, day).open)
        except KeyError:
            return day.weekday() < 5

    def day_loadable(self, day: date) -> bool:
        for handler in self.data_handlers.values():
            ready = getattr(handler, "day_ready", None)
            if not callable(ready):
                continue
            try:
                if not ready(day):
                    return False
            except Exception:
                return False
        return True
