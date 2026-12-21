from __future__ import annotations

import json
from datetime import date, timedelta

from fastapi import Request

from core.scheduling.market_calendar import (
    CLOSE,
    HOURS,
    OPEN,
    SEGMENT_NAMES,
    SHOWN_SEGMENTS,
    Calendar,
    InvalidHours,
    Session,
    check_sessions,
    hhmm,
    ist_today,
    parse_hhmm,
)

from ...database import calendar_days as queries
from ...database.calendar_store import load_calendar
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import MarketOverride
from ...nats.calendar import calendar_changed
from ...schemas.calendar import clean_reason
from ...schemas.calendar_days import DayChangeIn, DayChangeOut, SegmentDay
from ..access.auth import Owner
from ..updates import post_update
from .calendar import WEEKDAY_NAMES, day_out, session_out

AS_CALENDAR = "calendar"
Wanted = dict[str, tuple[str, list[dict[str, str]]]]


def _plain(sessions) -> list[dict[str, str]]:
    return [{"start": hhmm(s.start), "end": hhmm(s.end)} for s in sessions]


def without_day(calendar: Calendar, day: date) -> Calendar:
    return Calendar(
        hours=calendar.hours,
        events=calendar.events,
        overrides=[o for o in calendar.overrides if o.day != day],
    )


def day_change_out(calendar: Calendar, day: date) -> DayChangeOut:
    base = without_day(calendar, day)
    segments = []
    reasons = []
    for segment in SHOWN_SEGMENTS:
        now = calendar.day(segment, day)
        if now.override is not None:
            reasons.append(now.override.reason)
        segments.append(
            SegmentDay(
                segment=segment,
                name=SEGMENT_NAMES[segment],
                calendar=day_out(base.day(segment, day)),
                now=day_out(now),
                change=now.override.action if now.override else AS_CALENDAR,
                defaults=[session_out(s) for s in calendar.hours[segment].sessions_on(day)],
            )
        )
    return DayChangeOut(
        date=day,
        weekday=WEEKDAY_NAMES[day.weekday()],
        editable=day >= ist_today(),
        reason=next(iter(dict.fromkeys(reasons)), None),
        segments=segments,
    )


def wanted_changes(body: DayChangeIn) -> Wanted:
    errors: dict[str, str] = {}
    wanted: Wanted = {}
    for key, item in body.segments.items():
        segment = key.strip().upper()
        if segment not in SHOWN_SEGMENTS:
            errors[f"segments.{key}"] = f"Unknown segment {key}."
            continue
        sessions: list[dict[str, str]] = []
        if item.change == HOURS:
            try:
                parsed = [
                    Session(parse_hhmm(s.start, segment), parse_hhmm(s.end, segment)) for s in item.sessions
                ]
                sessions = _plain(check_sessions(parsed, segment))
            except InvalidHours as exc:
                errors[f"segments.{segment}"] = exc.message
                continue
        wanted[segment] = (item.change, sessions)
    if errors:
        raise FieldErrors(errors)
    return wanted


def plan_rows(
    wanted: Wanted, defaults: dict[str, list[dict[str, str]]]
) -> list[tuple[str, list[str], list[dict[str, str]]]]:
    groups: dict[tuple[str, str], list[str]] = {}
    for segment in SHOWN_SEGMENTS:
        if segment not in wanted:
            continue
        action, sessions = wanted[segment]
        if action == AS_CALENDAR:
            continue
        if action == HOURS and sessions == defaults.get(segment):
            action = OPEN
        groups.setdefault((action, json.dumps(sessions if action == HOURS else [])), []).append(segment)
    return [(action, segments, json.loads(sessions)) for (action, sessions), segments in groups.items()]


def describe_change(day: date, rows: list[tuple[str, list[str], list[dict[str, str]]]]) -> str:
    when = f"{WEEKDAY_NAMES[day.weekday()]} {day.day} {day.strftime('%b %Y')}"
    if not rows:
        return f"{when} follows the Volrix calendar again"
    parts = []
    for action, segments, sessions in rows:
        names = ", ".join(SEGMENT_NAMES[s] for s in segments)
        if action == CLOSE:
            parts.append(f"{names} closed")
        elif action == OPEN:
            parts.append(f"{names} default hours")
        else:
            parts.append(f"{names} " + ", ".join(f"{s['start']}–{s['end']}" for s in sessions))
    return f"{when} · " + "; ".join(parts)


async def read_day_change(day: date, db: Db) -> DayChangeOut:
    calendar = await load_calendar(db, day - timedelta(days=1), day + timedelta(days=1))
    await db.commit()
    return day_change_out(calendar, day)


async def change_day(day: date, body: DayChangeIn, request: Request, db: Db, owner: Owner) -> DayChangeOut:
    if day < ist_today():
        raise FieldErrors({"date": "Pick today or a later date."})
    wanted = wanted_changes(body)
    changing = any(action != AS_CALENDAR for action, _ in wanted.values())
    reason = ""
    if changing:
        try:
            reason = clean_reason(body.reason)
        except ValueError as exc:
            raise FieldErrors({"reason": str(exc)}) from None
    calendar = await load_calendar(db, day - timedelta(days=1), day + timedelta(days=1))
    defaults = {s: _plain(calendar.hours[s].sessions_on(day)) for s in SHOWN_SEGMENTS}
    rows = plan_rows(wanted, defaults)
    existing = list(await queries.overrides_on(db, day))
    touched = False
    now = utcnow()
    for row in existing:
        left = [s for s in row.segments or () if s not in wanted]
        if len(left) == len(row.segments or ()):
            continue
        touched = True
        if left:
            row.segments, row.updated_at = left, now
        else:
            await queries.delete_override(db, row)
    for action, segments, sessions in rows:
        queries.add_override(
            db,
            MarketOverride(
                day=day,
                segments=segments,
                action=action,
                sessions=sessions,
                reason=reason,
                created_by=owner.email,
                created_at=now,
                updated_at=now,
            ),
        )
    if rows or touched:
        await db.flush()
        await post_update(
            db,
            level="info",
            category="calendar",
            title=f"Calendar day {'changed' if rows else 'reset'}: {describe_change(day, rows)}",
            message=f"Reason: {reason}" if rows else "Your change for this day was removed.",
        )
    await db.commit()
    if rows or touched:
        await calendar_changed(request, "override")
    calendar = await load_calendar(db, day - timedelta(days=1), day + timedelta(days=1))
    await db.commit()
    return day_change_out(calendar, day)
