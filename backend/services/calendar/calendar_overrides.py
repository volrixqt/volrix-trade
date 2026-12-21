from __future__ import annotations

import json
from datetime import date, timedelta

from fastapi import HTTPException, Request, status

from core.scheduling.market_calendar import (
    CLOSE,
    HOURS,
    OPEN,
    SEGMENT_NAMES,
    SEGMENTS,
    SHOWN_SEGMENTS,
    InvalidHours,
    Session,
    check_sessions,
    hhmm,
    ist_today,
    parse_hhmm,
)

from ...database import calendar as queries
from ...database.calendar_store import load_calendar
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import MarketOverride
from ...nats.calendar import calendar_changed
from ...schemas.calendar import OverrideIn, OverrideOut, TradingDayIn, TradingDayOut
from ..access.auth import Owner
from ..updates import post_update
from .calendar import WEEKDAY_NAMES, override_out, trading_day_out


def _sessions(body: OverrideIn) -> list[dict[str, str]]:
    if body.action != HOURS:
        return []
    try:
        parsed = [
            Session(parse_hhmm(item.start, "sessions"), parse_hhmm(item.end, "sessions"))
            for item in body.sessions
        ]
        sessions = check_sessions(parsed)
    except InvalidHours as exc:
        raise FieldErrors({"sessions": exc.message}) from None
    return [{"start": hhmm(s.start), "end": hhmm(s.end)} for s in sessions]


async def _check_override(db, body: OverrideIn, override_id: int | None = None) -> None:
    if body.date < ist_today():
        raise FieldErrors({"date": "Pick today or a later date."})
    clashing = await queries.overrides_on(db, body.date)
    for row in clashing:
        if row.id == override_id:
            continue
        shared = [s for s in row.segments or () if s in body.segments]
        if shared:
            names = ", ".join(SEGMENT_NAMES[s] for s in shared)
            raise FieldErrors(
                {
                    "segments": f"{names} already has an override on {_long(body.date)}; edit or remove it first."
                }
            )


def _long(day: date) -> str:
    return f"{day.day} {day.strftime('%b %Y')}"


def describe_override(action: str, segments: list[str], day: date, sessions: list[dict[str, str]]) -> str:
    names = ", ".join(SEGMENT_NAMES[s] for s in segments)
    if action == CLOSE:
        what = "closed"
    elif action == OPEN:
        what = "open on the default hours"
    else:
        what = "open " + ", ".join(f"{s['start']}–{s['end']}" for s in sessions)
    return f"{names} {what} on {_long(day)}"


async def list_overrides(db: Db, include_past: bool = False) -> list[OverrideOut]:
    since = None if include_past else ist_today()
    return [override_out(row) for row in await queries.overrides_listed(db, since)]


async def create_override(body: OverrideIn, request: Request, db: Db, owner: Owner) -> OverrideOut:
    sessions = _sessions(body)
    await _check_override(db, body)
    now = utcnow()
    row = MarketOverride(
        day=body.date,
        segments=body.segments,
        action=body.action,
        sessions=sessions,
        reason=body.reason,
        created_by=owner.email,
        created_at=now,
        updated_at=now,
    )
    queries.add_override(db, row)
    await db.flush()
    await post_update(
        db,
        level="info",
        category="calendar",
        title=f"Calendar override added: {describe_override(body.action, body.segments, body.date, sessions)}",
        message=f"Reason: {body.reason}",
    )
    await db.commit()
    await calendar_changed(request, "override")
    return override_out(row)


async def update_override(
    override_id: int, body: OverrideIn, request: Request, db: Db, owner: Owner
) -> OverrideOut:
    row = await queries.override_by_id(db, override_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This override doesn't exist.")
    sessions = _sessions(body)
    await _check_override(db, body, override_id)
    row.day, row.segments, row.action = body.date, body.segments, body.action
    row.sessions, row.reason = sessions, body.reason
    row.created_by = owner.email
    row.updated_at = utcnow()
    await post_update(
        db,
        level="info",
        category="calendar",
        title=f"Calendar override changed: {describe_override(body.action, body.segments, body.date, sessions)}",
        message=f"Reason: {body.reason}",
    )
    await db.commit()
    await calendar_changed(request, "override")
    return override_out(row)


async def delete_override(override_id: int, request: Request, db: Db) -> None:
    row = await queries.override_by_id(db, override_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This override doesn't exist.")
    described = describe_override(row.action, list(row.segments or ()), row.day, list(row.sessions or ()))
    reason = row.reason
    await queries.delete_override(db, row)
    await post_update(
        db,
        level="info",
        category="calendar",
        title=f"Calendar override removed: {described}",
        message=f"It was added because: {reason}",
    )
    await db.commit()
    await calendar_changed(request, "override")


def _entry_sessions(body: TradingDayIn) -> dict[str, list[dict[str, str]]]:
    errors: dict[str, str] = {}
    wanted: dict[str, list[dict[str, str]]] = {}
    for segment, items in body.segments.items():
        key = segment.strip().upper()
        if key not in SEGMENTS:
            errors[f"segments.{segment}"] = f"Unknown segment {segment}."
            continue
        try:
            parsed = [Session(parse_hhmm(i.start, key), parse_hhmm(i.end, key)) for i in items]
            sessions = check_sessions(parsed, key)
        except InvalidHours as exc:
            errors[f"segments.{key}"] = exc.message
            continue
        wanted[key] = [{"start": hhmm(x.start), "end": hhmm(x.end)} for x in sessions]
    if not wanted and not errors:
        errors["segments"] = "Choose at least one segment."
    if errors:
        raise FieldErrors(errors)
    return {s: wanted[s] for s in SEGMENTS if s in wanted}


def timings(sessions: list[dict[str, str]]) -> str:
    return ", ".join(f"{x['start']}–{x['end']}" for x in sessions) or "default hours"


def describe_entry(day: date, sessions: dict[str, list[dict[str, str]]]) -> str:
    parts = [f"{SEGMENT_NAMES[s]} {timings(items)}" for s, items in sessions.items() if s in SEGMENT_NAMES]
    return f"{WEEKDAY_NAMES[day.weekday()]} {_long(day)} · " + "; ".join(parts)


async def add_trading_day(body: TradingDayIn, request: Request, db: Db, owner: Owner) -> TradingDayOut:
    sessions = _entry_sessions(body)
    await _check_override(
        db, OverrideIn(date=body.date, segments=list(sessions), action=HOURS, reason=body.reason)
    )
    groups: dict[str, list[str]] = {}
    for segment, items in sessions.items():
        groups.setdefault(json.dumps(items), []).append(segment)
    now = utcnow()
    for items, segments in groups.items():
        queries.add_override(
            db,
            MarketOverride(
                day=body.date,
                segments=segments,
                action=HOURS,
                sessions=json.loads(items),
                reason=body.reason,
                created_by=owner.email,
                created_at=now,
                updated_at=now,
            ),
        )
    await db.flush()
    await post_update(
        db,
        level="info",
        category="calendar",
        title=f"Trading day added: {describe_entry(body.date, sessions)}",
        message=f"Reason: {body.reason}",
    )
    await db.commit()
    await calendar_changed(request, "override")
    calendar = await load_calendar(db, body.date - timedelta(days=1), body.date + timedelta(days=1))
    await db.commit()
    added = calendar.trading_day_on(SHOWN_SEGMENTS, body.date)
    if added is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "The trading day wasn't saved.")
    return trading_day_out(added)


async def remove_trading_day(day: date, request: Request, db: Db) -> None:
    rows = list(await queries.entries_on(db, day))
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no trading-day entry on this date.")
    sessions = {segment: list(row.sessions or ()) for row in rows for segment in row.segments or ()}
    ordered = {s: sessions[s] for s in SEGMENTS if s in sessions}
    reasons = "; ".join(dict.fromkeys(row.reason for row in rows))
    for row in rows:
        await queries.delete_override(db, row)
    await post_update(
        db,
        level="info",
        category="calendar",
        title=f"Trading day removed: {describe_entry(day, ordered)}",
        message=f"It was added because: {reasons}",
    )
    await db.commit()
    await calendar_changed(request, "override")
