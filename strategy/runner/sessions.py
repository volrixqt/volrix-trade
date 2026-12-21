from __future__ import annotations

import traceback
from datetime import date, datetime, timedelta

from core.scheduling.market_calendar import session_end
from strategy.runner.times import MINUTE, naive_stamp


class SessionMixin:
    def in_session(self, candle: datetime, segment: str | None = None) -> bool:
        try:
            return (
                self.calendar.day(segment or self.segment, candle.date()).session_at(candle.time())
                is not None
            )
        except KeyError:
            return False

    def session_over(self, day: date, grace: timedelta = timedelta(0)) -> bool:
        now = self.now_ist()
        try:
            sessions = self.calendar.day(self.segment, day).sessions
        except KeyError:
            sessions = ()
        if not sessions:
            return now.date() > day
        return now >= session_end(day, sessions[-1]) + grace

    def stamp_set(self) -> frozenset:
        raw = getattr(self.data, "_currentTimeStamps", None)
        if raw is None:
            return frozenset()
        try:
            key = (id(raw), len(raw))
        except TypeError:
            return frozenset()
        if key != self.stamps_key:
            self.stamps = frozenset(s for s in (naive_stamp(v) for v in raw) if s is not None)
            self.stamps_key = key
        return self.stamps

    def day_end(self, day: date) -> datetime | None:
        try:
            sessions = self.calendar.day(self.segment, day).sessions
        except KeyError:
            return None
        if not sessions:
            return None
        return session_end(day, sessions[-1]).replace(tzinfo=None)

    def last_session_minute(self, candle: datetime) -> bool:
        end = self.day_end(candle.date())
        return end is not None and candle + MINUTE >= end

    def origin_minutes(self, day: date) -> int:
        origin = getattr(self.data, "_origin", None)
        if not callable(origin):
            return 0
        try:
            start = origin(day)
        except Exception:
            return 0
        return start.hour * 60 + start.minute

    def closes_timeframe(self, candle: datetime) -> bool:
        if self.timeframe <= 1:
            return True
        rule = getattr(self.data, "closes_candle", None)
        if self.delta and not callable(rule):
            day_minute = (candle.hour * 60 + candle.minute - self.origin_minutes(candle.date())) % 1440
            return (day_minute + 1) % self.timeframe == 0
        if callable(rule):
            try:
                return bool(rule(candle))
            except Exception:
                self.events.log(
                    f"Couldn't tell whether {candle:%H:%M} closes a candle:\n{traceback.format_exc()}",
                    "error",
                )
        opened = candle - timedelta(minutes=self.timeframe - 1)
        stamps = self.stamp_set()
        if stamps:
            return opened in stamps
        try:
            session = self.calendar.day(self.segment, candle.date()).session_at(candle.time())
        except KeyError:
            return False
        if session is None:
            return False
        elapsed = (candle - datetime.combine(candle.date(), session.start)) // MINUTE
        return (elapsed + 1) % self.timeframe == 0
