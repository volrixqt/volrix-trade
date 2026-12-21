from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta

from core.scheduling.market_calendar import IST, Calendar, session_end

from ..config.control import HORIZON_DAYS, LEAD


def windows(
    calendar: Calendar, segments: Iterable[str], start: date, days: int = HORIZON_DAYS, lead: timedelta = LEAD
) -> list[tuple[datetime, datetime]]:
    spans: list[tuple[datetime, datetime]] = []
    wanted = [s for s in segments if s in calendar.hours]
    for offset in range(-1, days):
        day = start + timedelta(days=offset)
        for segment in wanted:
            for session in calendar.day(segment, day).sessions:
                spans.append(
                    (
                        datetime.combine(day, session.start, IST) - lead,
                        session_end(day, session),
                    )
                )
    spans.sort()
    merged: list[tuple[datetime, datetime]] = []
    for begin, end in spans:
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((begin, end))
    return merged


def state(
    calendar: Calendar, segments: Iterable[str], now: datetime, lead: timedelta = LEAD
) -> tuple[bool, datetime | None, tuple[datetime, datetime] | None]:
    local = now.astimezone(IST)
    spans = windows(calendar, segments, local.date(), lead=lead)
    for begin, end in spans:
        if begin <= local < end:
            return True, end, (begin, end)
        if begin > local:
            return False, begin, (begin, end)
    return False, None, None
