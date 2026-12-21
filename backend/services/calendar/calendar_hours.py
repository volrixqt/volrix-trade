from __future__ import annotations

from fastapi import Request

from core.scheduling.market_calendar import (
    DEFAULT_HOURS,
    MCX_FO,
    SEGMENT_NAMES,
    SEGMENTS,
    InvalidHours,
    SegmentHours,
    Session,
    SessionTemplate,
    check_hours,
    hhmm,
    ist_today,
    mcx_close,
    parse_hhmm,
    us_dst,
)

from ...database.calendar_store import load_hours, save_hours
from ...database.session import Db
from ...exceptions.errors import FieldErrors
from ...nats.calendar import calendar_changed
from ...schemas.calendar import HoursIn, HoursOut, HoursPage, SegmentHoursIn, TemplateOut
from ..updates import post_update
from .calendar import session_out


def hours_out(hours: SegmentHours) -> HoursOut:
    return HoursOut(
        segment=hours.segment,
        name=SEGMENT_NAMES[hours.segment],
        pre_open=session_out(hours.pre_open) if hours.pre_open else None,
        sessions=[
            TemplateOut(name=t.name, start=hhmm(t.start), end=hhmm(t.end), auto_close=t.end is None)
            for t in hours.sessions
        ],
        default=DEFAULT_HOURS[hours.segment].to_dict(),
    )


def _hours_page(hours: dict[str, SegmentHours]) -> HoursPage:
    today = ist_today()
    return HoursPage(
        segments=[hours_out(hours[s]) for s in SEGMENTS],
        mcx_close_today=hhmm(mcx_close(today)),
        us_dst_today=us_dst(today),
    )


async def read_hours(db: Db) -> HoursPage:
    hours = await load_hours(db)
    await db.commit()
    return _hours_page(hours)


def _parse_hours(segment: str, body: SegmentHoursIn) -> SegmentHours:
    pre = None
    if body.pre_open is not None and (body.pre_open.start or body.pre_open.end):
        pre = Session(
            parse_hhmm(body.pre_open.start, segment), parse_hhmm(body.pre_open.end, segment), "pre_open"
        )
    templates = []
    for index, item in enumerate(body.sessions):
        auto = item.auto_close and segment == MCX_FO
        name = (item.name or "session").strip().lower()[:20] or "session"
        if segment == MCX_FO and len(body.sessions) == 2:
            name = ("morning", "evening")[index]
        templates.append(
            SessionTemplate(
                name,
                parse_hhmm(item.start, segment),
                None if auto else parse_hhmm(item.end, segment),
            )
        )
    return check_hours(SegmentHours(segment, tuple(templates), pre))


async def save_market_hours(body: HoursIn, request: Request, db: Db) -> HoursPage:
    hours = await load_hours(db)
    errors: dict[str, str] = {}
    changed = []
    for segment, item in body.segments.items():
        if segment not in SEGMENTS:
            errors[segment] = f"Unknown segment {segment}."
            continue
        try:
            parsed = _parse_hours(segment, item)
        except InvalidHours as exc:
            errors[segment] = exc.message
            continue
        if parsed != hours[segment]:
            hours[segment] = parsed
            changed.append(segment)
    if errors:
        raise FieldErrors(errors)
    if changed:
        await save_hours(db, hours)
        lines = []
        for segment in changed:
            item = hours[segment]
            sessions = ", ".join(
                f"{hhmm(t.start)}–{hhmm(t.end) if t.end else 'MCX close'}" for t in item.sessions
            )
            pre = (
                f" (pre-open {hhmm(item.pre_open.start)}–{hhmm(item.pre_open.end)})" if item.pre_open else ""
            )
            lines.append(f"{SEGMENT_NAMES[segment]}: {sessions}{pre}")
        await post_update(
            db,
            level="info",
            category="calendar",
            title="Default market hours changed",
            message="\n".join(lines),
        )
    await db.commit()
    if changed:
        await calendar_changed(request, "hours")
    return _hours_page(hours)
