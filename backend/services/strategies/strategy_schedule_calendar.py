from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from core.scheduling.autologin import LoginSchedule
from core.scheduling.market_calendar import SEGMENT_NAMES, SHOWN_SEGMENTS, Calendar, hhmm
from core.scheduling.schedules import HISTORY_MCX_JOB, HISTORY_NSE_BSE_JOB, SCHEDULED_JOBS

from ...database.calendar_store import EXPIRY
from ...models import CalendarEvent
from ...schemas.strategy_schedule import EventOut, JobOut, MarketDay
from .strategy_schedule_plan import is_open

STREAM_LEAD_MINUTES = 3


def market_days(calendar: Calendar, day: date) -> list[MarketDay]:
    out = []
    for segment in SHOWN_SEGMENTS:
        try:
            found = calendar.day(segment, day)
        except KeyError:
            continue
        hours = ", ".join(f"{hhmm(s.start)}–{hhmm(s.end)}" for s in found.sessions) or None
        out.append(
            MarketDay(
                segment=segment,
                name=SEGMENT_NAMES.get(segment, segment),
                open=found.open,
                hours=hours if found.open else None,
                titles=list(dict.fromkeys([*found.titles, *found.specials])),
                source=found.source,
            )
        )
    return out


FAMILIES = {
    "holiday": "holidays",
    "special_session": "holidays",
    "maintenance": "holidays",
    "expiry": "expiries",
    "macro": "economy",
    "budget": "economy",
    "policy_change": "changes",
}
TYPE_NAMES = {
    "holiday": "Holiday",
    "special_session": "Special session",
    "maintenance": "Maintenance",
    "macro": "Economy",
    "budget": "Union Budget",
    "policy_change": "Exchange change",
}


def holiday_name(title: str) -> str:
    name = re.sub(r"^[A-Z][A-Z0-9 &]{1,12}:\s*", "", title).rstrip("*").strip() or title
    if name != name.upper() or not re.search(r"[A-Z]", name):
        return name
    return re.sub(r"(^|[\s(/-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), name.lower())


def _contracts(kinds: list[str]) -> tuple[str, str] | None:
    futures = "FUTURES" in kinds
    options = any(k in ("OPTIONS", "MOVE_OPTIONS") for k in kinds)
    if futures and options:
        return "F&O", "futures & options"
    if futures:
        return "FUT", "futures"
    if options:
        return "OPT", "options"
    return None


def _expiry_name(names: list[str], stocks: bool, markets: list[str]) -> str:
    if stocks:
        return f"{', '.join(markets) or 'Stock'} stocks"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:2])}{f' +{len(names) - 2}' if len(names) > 2 else ''}"


def _rank(kind: str, importance: str | None, index: bool, mcx: bool, minor: bool) -> int:
    if kind == "holiday":
        return 0
    if kind == "special_session":
        return 1
    if kind == "budget" or (importance == "high" and kind in ("macro", "policy_change")):
        return 2
    if kind == "expiry" and index:
        return 3
    if kind == "expiry" and mcx:
        return 4
    if kind == "expiry" and not minor:
        return 5
    return 6 + int(minor)


def day_events(rows: list[CalendarEvent], day: date) -> list[EventOut]:
    ranked: list[tuple[int, EventOut]] = []
    expiries: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        if not row.start_date <= day <= row.end_date:
            continue
        details = row.details or {}
        markets = list(row.markets or [])
        if row.event_type == EXPIRY:
            segments = list(row.segments or [])
            kinds = sorted(str(k) for k in details.get("contract_types") or ())
            frequency = str(details.get("expiry_type") or "unknown")
            stocks = "STOCK_DERIVATIVES" in segments
            key = (tuple(markets), frequency, tuple(kinds), stocks, "COMMODITY_DERIVATIVES" in segments)
            group = expiries.setdefault(key, {"names": [], "segments": segments})
            for name in details.get("symbols") or [holiday_name(row.title)]:
                if name not in group["names"]:
                    group["names"].append(str(name))
            continue
        kind = row.event_type
        if kind not in FAMILIES:
            continue
        importance = details.get("importance")
        if kind in ("holiday", "special_session"):
            label = holiday_name(row.title)
        else:
            label = re.sub(r"^([^:]{1,24}):\s*", r"\1 · ", row.title)
        detail = " · ".join(filter(None, [TYPE_NAMES.get(kind, kind), ", ".join(markets)]))
        event = EventOut(
            kind=kind, family=FAMILIES[kind], label=label, title=label, detail=detail, importance=importance
        )
        ranked.append((_rank(kind, importance, False, False, False), event))
    for (markets, frequency, kinds, stocks, commodity), group in expiries.items():
        name = _expiry_name(group["names"], stocks, list(markets))
        contracts = _contracts(list(kinds)) if commodity else None
        crypto = any(m in ("DELTA", "CRYPTO") for m in markets)
        minor = crypto and frequency == "daily"
        kind_words = " ".join(
            filter(
                None,
                [
                    frequency if frequency != "unknown" else None,
                    contracts[1] if contracts else None,
                    "expiry",
                ],
            )
        )
        title = f"{name} · {kind_words[:1].upper()}{kind_words[1:]}"
        label = f"{name} {contracts[0]}" if contracts else f"{name} expiry"
        index = (
            not stocks
            and "INDEX_DERIVATIVES" in group["segments"]
            and any(m in ("NSE", "BSE") for m in markets)
        )
        event = EventOut(
            kind="expiry",
            family="expiries",
            label=label,
            title=title,
            detail=" · ".join(
                filter(
                    None, [", ".join(markets), ", ".join(group["names"]) if len(group["names"]) > 2 else None]
                )
            ),
            minor=minor,
        )
        ranked.append((_rank("expiry", None, index, "MCX" in markets, minor), event))
    ranked.sort(key=lambda item: (item[0], item[1].label))
    return [event for _, event in ranked]


def open_any(calendar: Calendar, segments: tuple[str, ...], day: date) -> bool:
    return any(is_open(calendar, segment, day) for segment in segments)


def day_jobs(
    calendar: Calendar,
    day: date,
    times: dict[str, str],
    logins: list[LoginSchedule],
    delta: bool,
) -> list[JobOut]:
    jobs: list[JobOut] = []
    nse_bse = ("NSE_EQ", "NSE_FO", "BSE_FO")
    for job in SCHEDULED_JOBS:
        at = times.get(job.key) or hhmm(job.default) or ""
        if job.key == HISTORY_NSE_BSE_JOB and not open_any(calendar, nse_bse, day):
            continue
        if job.key == HISTORY_MCX_JOB and not is_open(calendar, "MCX_FO", day - timedelta(days=1)):
            continue
        jobs.append(JobOut(at=at, kind="job", label=job.label, detail=job.description))
    for login in logins:
        if login.runs_on(day, calendar):
            jobs.append(
                JobOut(
                    at=hhmm(login.at) or "",
                    kind="login",
                    label=f"Auto-login · {login.label}",
                    detail=login.broker,
                )
            )
    windows: list[tuple[str, str, str]] = []
    for segment in SHOWN_SEGMENTS:
        try:
            found = calendar.day(segment, day)
        except KeyError:
            continue
        if found.open and found.sessions:
            windows.append((hhmm(found.sessions[0].start) or "", hhmm(found.sessions[-1].end) or "", segment))
    if windows:
        first = min(w[0] for w in windows)
        start = (datetime.strptime(first, "%H:%M") - timedelta(minutes=STREAM_LEAD_MINUTES)).strftime("%H:%M")
        names = ", ".join(SEGMENT_NAMES.get(w[2], w[2]) for w in windows)
        jobs.append(
            JobOut(
                at=start, until=max(w[1] for w in windows), kind="stream", label="Data stream", detail=names
            )
        )
    if delta:
        jobs.append(
            JobOut(
                at="00:00",
                until="24:00",
                kind="stream",
                label="Data stream · Delta",
                detail="Round the clock",
            )
        )
    return sorted(jobs, key=lambda job: (job.at, job.kind))
