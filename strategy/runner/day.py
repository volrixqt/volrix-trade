from __future__ import annotations

import contextlib
import traceback
from concurrent.futures import Future
from datetime import date

from core.strategies.schedule import RUN, SKIP, day_field, day_overrides_key
from strategy.database.variables import restore_values

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY_STAGES = (("day_sync", "legs"), ("init", "init"), ("data", "data"), ("new_day", "onNewDay"))


class DayMixin:
    def begin_day(self, day: date, label: str, sync: Future | None, refresh: bool) -> bool:
        began = self.clock()
        first = len(self.stages)
        self.newday = True
        self.backfill_cleared = False
        self.backfill_seen = set()
        self.backfill_announced = set()
        self.backfill_until = {}
        self.backfill_lost = frozenset()
        self.backfill_lost_fields = frozenset()
        self.backfill_unread = frozenset()
        self.backfill_since = None
        self.stamps_key = None
        with contextlib.suppress(Exception):
            self.variables.touch()
        ok, reason = self.matches_trading_day(day)
        self.day_ok = ok
        if not ok:
            self.prepared_ms = None
            self.events.log(reason)
            self.set_state("waiting", reason)
            return True
        if not self.autorun and self.once_day is None:
            self.keep_once_day(day)
            self.events.log(f"Autorun is off: this run trades the session of {day:%a %d %b %Y}, then stops.")
        with self.stage("day_sync"):
            snapshots = self.sync_snapshots(label, sync, refresh)
        if snapshots is None:
            return False
        self.archive_earlier(snapshots, day)
        previous, self.last_day = self.last_day, day
        continued = None
        if self.init_ran_at_start:
            self.init_ran_at_start = False
        elif self.should_init(day):
            self.strategy._continuedFrom = None
            with self.stage("init"):
                ok = self.guarded("init()", self.strategy.runInit)
            if not ok:
                self.day_ok = False
                reason = (
                    f"init() raised on {day:%d %b %Y}, so the strategy sits out the day. "
                    "Open legs stay with the leg handler and keep their stops."
                )
                self.events.log(reason, "error")
                self.set_state("waiting", reason)
                return True
        else:
            self.strategy._continuedFrom = continued = previous
        self.prepare_data(day)
        with self.stage("new_day"):
            self.guarded("onNewDay()", self.strategy.runNewDay)
        took = self.day_start_note(first, began, self.prepared_ms)
        self.prepared_ms = None
        restored, self.restored = self.restored, None
        if restored is not None and restored[0] == day:
            legs = dict(self.strategy.__dict__.get("_Legs") or {})
            restore_values(self.strategy, restored[1], restored[2], legs)
            self.events.log(f"Continuing {day.isoformat()} with the restored variables ({took}).")
            return True
        self.events.log(f"New trading day {day.isoformat()} ({took}).")
        if continued is not None:
            self.events.log(f"Continuing the positional state saved on {continued.isoformat()}.")
        return True

    def day_start_note(self, first: int, began: float, ahead: int | None) -> str:
        took: dict[str, int] = {}
        for name, _, ms in self.stages[first:]:
            took[name] = took.get(name, 0) + ms
        parts = [f"{shown} {took[name]}" for name, shown in DAY_STAGES if name in took]
        note = f"day start {int((self.clock() - began) * 1000)} ms: {', '.join(parts)}"
        if ahead is not None:
            note += f"; data prepared ahead in {ahead} ms"
        return note

    def should_init(self, day: date) -> bool:
        strategy = self.strategy
        if strategy.intraday:
            return True
        return not (strategy._continueVars or self.carries_over(day))

    def carries_over(self, day: date) -> bool:
        strategy = self.strategy
        if strategy.position:
            return True
        if not getattr(strategy, "WTonPos", True) or getattr(self.data, "handlers", None):
            return False
        for leg in list((strategy._Legs or {}).values()):
            if getattr(leg, "state", None) != "WT":
                continue
            expiry = getattr(leg, "selectedExp", None)
            if expiry is None:
                return True
            try:
                if expiry >= day:
                    return True
            except TypeError:
                return True
        return False

    def matches_trading_day(self, day: date) -> tuple[bool, str]:
        for name, handler in self.data_handlers.items():
            if handler is getattr(self.data, "primary", self.data):
                continue
            segment = self.handler_segments[name]
            try:
                open_today = self.calendar.day(segment, day).open
            except KeyError:
                open_today = day.weekday() < 5
            if not open_today:
                return False, f"Not a trading day for this strategy ({name}'s market, {segment}, is closed)."
        override = self.day_override(day)
        if override == SKIP:
            return False, f"Skipped on the calendar for {day:%d %b %Y}."
        if override == RUN:
            self.events.log(f"Added on the calendar for {day:%d %b %Y}.")
            return True, ""
        by = self.params.get("trading_days_by") or "all"
        values = self.params.get("trading_days") or []
        if by == "days":
            wanted = {int(v) for v in values}
            if day.weekday() in wanted:
                return True, ""
            return False, f"Not a trading day for this strategy ({WEEKDAYS[day.weekday()]} isn't selected)."
        if by == "dte":
            dte = self.nearest_dte(day)
            if dte is None:
                return False, "Not a trading day for this strategy: the days to expiry aren't known."
            if int(dte) in {abs(int(v)) for v in values}:
                return True, ""
            return False, f"Not a trading day for this strategy ({dte} trading day(s) to expiry)."
        return True, ""

    def day_override(self, day: date) -> str | None:
        if self.redis is None:
            return None
        try:
            value = self.redis.hget(day_overrides_key(self.strategy_id), day_field(day))
        except Exception:
            return None
        if isinstance(value, bytes):
            value = value.decode()
        return value if value in (RUN, SKIP) else None

    def nearest_dte(self, day: date) -> int | None:
        method = getattr(self.data, "nearest_dte", None)
        if callable(method):
            try:
                return method(day)
            except Exception:
                self.events.log(f"Couldn't work out the days to expiry:\n{traceback.format_exc()}", "error")
                return None
        setter = getattr(self.data, "set_expiries", None)
        if callable(setter):
            self.guarded("Loading expiries", setter, day)
        sorted_expiries = getattr(self.data, "_sortedExp", None)
        if not isinstance(sorted_expiries, dict):
            return None
        if sorted_expiries.get("nearest_dte") is not None:
            return sorted_expiries["nearest_dte"]
        firsts = [
            values[0]
            for name, values in sorted_expiries.items()
            if str(name).endswith("_dte") and isinstance(values, list | tuple) and values
        ]
        numbers = [int(value) for value in firsts if isinstance(value, int | float)]
        return min(numbers) if numbers else None
