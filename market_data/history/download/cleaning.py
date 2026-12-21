from __future__ import annotations

from datetime import date, datetime

from brokers.shared.history import Row
from core.marketdata.history import SPOT, WorkItem, calendar_segment
from core.scheduling.market_calendar import IST, Calendar

EVERY_MINUTE = frozenset({"DELTA_FO", "DELTA_INDEX"})


def session_filter(calendar: Calendar, segment: str):
    cache: dict[date, tuple] = {}

    def keep(minute: int) -> bool:
        moment = datetime.fromtimestamp(minute / 1000, IST)
        day = moment.date()
        sessions = cache.get(day)
        if sessions is None:
            resolved = calendar.day(segment, day)
            sessions = resolved.sessions if resolved.open else calendar.hours[segment].sessions_on(day)
            cache[day] = sessions
        clock = moment.time()
        return any(session.contains(clock) for session in sessions)

    return keep


def clean(
    calendar: Calendar, item: WorkItem, parts: list[tuple[list[Row], str]]
) -> list[tuple[int, int, int, int, int, int, int | None, str]]:
    keep = session_filter(calendar, calendar_segment(item.key))
    spot = item.kind == SPOT or item.segment in EVERY_MINUTE
    seen: dict[int, tuple[int, int, int, int, int, int, int | None, str]] = {}
    for rows, source in parts:
        for minute, open_, high, low, close, volume, oi in rows:
            minute = int(minute)
            if minute in seen or not keep(minute):
                continue
            if not volume and not spot:
                continue
            seen[minute] = (
                minute,
                max(int(open_), 0),
                max(int(high), 0),
                max(int(low), 0),
                max(int(close), 0),
                max(int(volume or 0), 0),
                None if oi is None else max(int(oi), 0),
                source,
            )
    return [seen[minute] for minute in sorted(seen)]


def clean_daily(parts: list[tuple[list[Row], str]]) -> list[tuple[date, int, int, int, int, int, None, str]]:
    seen: dict[date, tuple[date, int, int, int, int, int, None, str]] = {}
    for rows, source in parts:
        for stamp, open_, high, low, close, volume, _oi in rows:
            day = datetime.fromtimestamp(int(stamp) / 1000, IST).date()
            if day in seen or min(int(open_), int(high), int(low), int(close)) <= 0:
                continue
            seen[day] = (day, int(open_), int(high), int(low), int(close), max(int(volume or 0), 0), None, source)
    return [seen[day] for day in sorted(seen)]
