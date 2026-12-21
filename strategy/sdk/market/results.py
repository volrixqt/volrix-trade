from __future__ import annotations

import bisect
import datetime as dt
import json
import logging
import os
import re
import time
import urllib.request
from urllib.parse import urlencode

import numpy as np

CALENDAR_URL = "https://api.volrix.ai"
DAY_KINDS = ("trading", "calendar")
BACK_DAYS = 500
AHEAD_DAYS = 200
PAGE = 500
MAX_PAGES = 20
TIMEOUT = 10.0
FAIL_PAUSE = 600.0
MONTHS = {
    name.lower(): number
    for number, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
         ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"),
         ("nov", "november"), ("dec", "december")],
        start=1,
    )
    for name in names
}
PERIOD = re.compile(r"(?:period|quarter|year|half year)[^.]*?ended\s+(?:on\s+)?(?:(\d{1,2})[\s-]+)?([A-Za-z]+)[\s,-]+(\d{4})", re.I)
CANCELLED = ("cancelled", "withdrawn")

log = logging.getLogger("volrix.strategy.data")


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "volrix-trade"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read())


def month_end(year: int, month: int) -> dt.date:
    first = dt.date(year + (month == 12), month % 12 + 1, 1)
    return first - dt.timedelta(days=1)


def quarter_before(day: dt.date) -> dt.date:
    month = (day.month - 1) // 3 * 3
    return month_end(day.year, month) if month else dt.date(day.year - 1, 12, 31)


def period_end(event: dict) -> dt.date:
    meeting = dt.date.fromisoformat(event["start_date"])
    match = PERIOD.search(event.get("description") or "")
    if match:
        month = MONTHS.get(match.group(2).lower())
        if month:
            end = month_end(int(match.group(3)), month)
            if end < meeting:
                return end
    return quarter_before(meeting)


def ist_naive(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).replace(tzinfo=None)
    return moment


def build(events: list[dict]) -> tuple[dict, ...]:
    periods: dict[dt.date, dict] = {}
    for event in events:
        day = dt.date.fromisoformat(event["start_date"])
        announced = ist_naive(event.get("announced_at")) or dt.datetime.combine(day, dt.time())
        entry = periods.setdefault(
            period_end(event), {"notices": [], "cancellations": [], "released_at": None}
        )
        if str(event.get("status") or "").lower() in CANCELLED:
            entry["cancellations"].append((announced, day))
        else:
            entry["notices"].append((announced, day))
            entry["released_at"] = entry["released_at"] or ist_naive(event.get("starts_at"))
    out = []
    for end, entry in periods.items():
        notices = sorted(entry["notices"])
        cancellations = sorted(entry["cancellations"])
        if not notices:
            continue
        cancelled = bool(cancellations) and cancellations[-1][0] >= notices[-1][0]
        out.append(
            {
                "period_end": end,
                "date": notices[-1][1],
                "released_at": entry["released_at"],
                "notices": tuple(notices),
                "cancellations": tuple(cancellations),
                "cancelled": cancelled,
            }
        )
    return tuple(sorted(out, key=lambda e: e["date"]))


class Results:
    def __init__(self, fetch=fetch_json, clock=time.monotonic, base: str | None = None) -> None:
        self.fetch = fetch
        self.clock = clock
        self.base = (base or os.environ.get("CALENDAR_URL") or CALENDAR_URL).rstrip("/")
        self.cache: dict[tuple[str, dt.date], tuple] = {}
        self.failed_at: float | None = None

    def events(self, symbol: str, today: dt.date) -> tuple:
        key = (symbol, today)
        if key in self.cache:
            return self.cache[key]
        if self.failed_at is not None and self.clock() - self.failed_at < FAIL_PAUSE:
            raise LookupError(f"Quarterly results for {symbol} aren't available from the market calendar right now.")
        rows: list[dict] = []
        try:
            for page in range(MAX_PAGES):
                query = urlencode(
                    {
                        "start_date": (today - dt.timedelta(days=BACK_DAYS)).isoformat(),
                        "end_date": (today + dt.timedelta(days=AHEAD_DAYS)).isoformat(),
                        "markets": "NSE",
                        "types": "earnings",
                        "symbols": symbol,
                        "order": "asc",
                        "limit": PAGE,
                        "offset": page * PAGE,
                    }
                )
                payload = self.fetch(f"{self.base}/calendar/events?{query}")
                data = payload.get("data") if isinstance(payload, dict) else None
                if not payload.get("status") or not isinstance(data, dict):
                    raise ValueError(str(payload.get("message") or "bad reply"))
                rows += [e for e in data.get("events") or [] if symbol in (e.get("symbols") or [])]
                if not data.get("next_offset"):
                    break
        except Exception as exc:
            if self.failed_at is None:
                log.warning("Quarterly results for %s aren't available from the market calendar (%s)", symbol, exc)
            self.failed_at = self.clock()
            raise LookupError(f"Quarterly results for {symbol} aren't available from the market calendar right now.") from None
        self.failed_at = None
        found = build(rows)
        self.cache = {k: v for k, v in self.cache.items() if k[1] == today}
        self.cache[key] = found
        return found


class SessionCalendar:
    def __init__(self, sessions):
        self.days = sorted(sessions)
        if not self.days:
            raise ValueError("No trading sessions")

    def _rank(self, day):
        count = bisect.bisect_right(self.days, day)
        last = self.days[-1]
        if day > last:
            count += int(np.busday_count(last + dt.timedelta(days=1), day + dt.timedelta(days=1)))
        return count

    def sessions_between(self, start, end):
        return self._rank(end) - self._rank(start)

    def first_session_after(self, day, inclusive=False):
        index = (bisect.bisect_left if inclusive else bisect.bisect_right)(self.days, day)
        if index < len(self.days):
            return self.days[index]
        candidate = max(day if inclusive else day + dt.timedelta(days=1), self.days[-1] + dt.timedelta(days=1))
        return np.busday_offset(candidate, 0, roll="forward").astype(dt.date)


def occurred(event, now):
    if event.get("cancelled"):
        return False
    if event["released_at"] is not None:
        return event["released_at"] <= now
    return event["date"] < now.date()


def reaction_session(event, calendar, close=dt.time(15, 30)):
    released = event["released_at"]
    if released is None:
        return calendar.first_session_after(event["date"])
    session = calendar.first_session_after(released.date(), inclusive=True)
    if session == released.date() and released.time() >= close:
        session = calendar.first_session_after(session)
    return session


def public(event, calendar, date=None, announced_at=None):
    date = date or event["date"]
    view = dict(event, date=date)
    if date != event["date"]:
        view["released_at"] = None
    return dict(
        period_end=event["period_end"],
        date=date,
        announced_at=announced_at,
        released_at=view["released_at"],
        release_time_known=view["released_at"] is not None,
        reaction_session=reaction_session(view, calendar),
    )


def last_results(events, now, calendar):
    past = [e for e in events if occurred(e, now)]
    if not past:
        return None
    event = past[-1]
    visible = [n for n in event["notices"] if n[0] <= now]
    return public(event, calendar, announced_at=visible[-1][0] if visible else None)


def next_results(events, now, calendar, known_only=True):
    for event in events:
        if occurred(event, now):
            continue
        if not known_only:
            if event.get("cancelled"):
                continue
            return public(event, calendar, announced_at=event["notices"][-1][0] if event["notices"] else None)
        visible = [n for n in event["notices"] if n[0] <= now]
        if not visible:
            continue
        announced_at, date = visible[-1]
        if any(announced_at <= at <= now and day == date for at, day in event.get("cancellations", ())):
            continue
        return public(event, calendar, date=date, announced_at=announced_at)
    return None


def day_count(kind, calendar, start, end):
    if kind not in DAY_KINDS:
        raise ValueError(f"kind must be one of {DAY_KINDS}, received {kind!r}")
    if kind == "calendar":
        return (end - start).days
    if end >= start:
        return calendar.sessions_between(start, end)
    return -calendar.sessions_between(end, start)


__all__ = ["Results", "SessionCalendar", "build", "day_count", "last_results", "next_results"]
