from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from core.scheduling.market_calendar import IST, Calendar, session_end

MINUTE = 60_000


def minute_of(ms: int) -> int:
    return ms - ms % MINUTE


def ist_date(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, UTC).astimezone(IST).date()


class SessionClock:
    def __init__(self, calendar: Calendar | None = None) -> None:
        self.calendar = calendar or Calendar()
        self._cache: dict[tuple[str, date], tuple[tuple[int, int], ...]] = {}
        self._minutes: dict[tuple[str, int], int] = {}
        self.version = 0

    def set_calendar(self, calendar: Calendar) -> None:
        self.calendar = calendar
        self._cache.clear()
        self._minutes.clear()
        self.version += 1

    def windows(self, segment: str, day: date) -> tuple[tuple[int, int], ...]:
        found = self._cache.get((segment, day))
        if found is None:
            resolved = self.calendar.day(segment, day)
            found = tuple(
                (
                    int(datetime.combine(day, s.start, IST).timestamp() * 1000),
                    int(session_end(day, s).timestamp() * 1000),
                )
                for s in resolved.sessions
            )
            if len(self._cache) > 4096:
                self._cache.clear()
            self._cache[(segment, day)] = found
        return found

    def opened(self, segment: str, ms: int) -> int | None:
        for start, end in self.windows(segment, ist_date(ms)):
            if start <= ms < end:
                return start
        return None

    def contains(self, segment: str, ms: int) -> bool:
        return self.opened(segment, ms) is not None

    def minute_state(self, segment: str, minute: int) -> int:
        found = self._minutes.get((segment, minute))
        if found is None:
            end = minute + MINUTE
            edges = (edge for window in self.windows(segment, ist_date(minute)) for edge in window)
            if any(minute < edge < end for edge in edges):
                found = -1
            else:
                found = 1 if self.contains(segment, minute) else 0
            if len(self._minutes) > 65536:
                self._minutes.clear()
            self._minutes[(segment, minute)] = found
        return found


IST_OFFSET_MS = 19_800_000
DAY_MS = 86_400_000


def trading_day(ms: int) -> int:
    return (ms + IST_OFFSET_MS) // DAY_MS


def next_boundary(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0) + timedelta(minutes=1)
