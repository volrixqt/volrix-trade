from __future__ import annotations

from datetime import date, datetime, time

from ..scheduling.market_calendar import IST, Calendar

SECONDS_PER_YEAR = 365 * 24 * 60 * 60
MIN_SECONDS = 1


def close_time(calendar: Calendar, segment: str, day: date) -> time:
    sessions = calendar.day(segment, day).sessions
    if not sessions:
        sessions = calendar.hours[segment].sessions_on(day)
    return sessions[-1].end


def expiry_ms(calendar: Calendar, segment: str, day: date) -> int:
    return int(datetime.combine(day, close_time(calendar, segment, day), IST).timestamp()) * 1000


def years(expiry_at_ms: int, minute_ms: int) -> float:
    return max((expiry_at_ms - minute_ms) / 1000, MIN_SECONDS) / SECONDS_PER_YEAR
