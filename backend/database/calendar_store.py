from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.scheduling.market_calendar import (
    DEFAULT_HOURS,
    SEARCH_DAYS,
    SEGMENTS,
    Calendar,
    Event,
    InvalidHours,
    Override,
    SegmentHours,
    Session,
    check_hours,
    ist_today,
    snapshot_window,
)

from ..models import CalendarEvent, MarketOverride
from .updates import load_setting, save_setting

HOURS_KEY = "market_hours"
SYNC_KEY = "calendar_sync"
HISTORY_DAYS = 7
EXPIRY = "expiry"


def parse_moment(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


async def load_hours(db: AsyncSession) -> dict[str, SegmentHours]:
    saved = await load_setting(db, HOURS_KEY)
    hours: dict[str, SegmentHours] = {}
    for segment in SEGMENTS:
        item = saved.get(segment)
        if isinstance(item, dict):
            try:
                hours[segment] = check_hours(SegmentHours.from_dict(segment, item))
                continue
            except InvalidHours:
                pass
        hours[segment] = DEFAULT_HOURS[segment]
    return hours


async def save_hours(db: AsyncSession, hours: dict[str, SegmentHours]) -> None:
    await save_setting(db, HOURS_KEY, {segment: item.to_dict() for segment, item in hours.items()})


def event_from_row(row: CalendarEvent) -> Event | None:
    return Event.from_volrix(
        {
            "id": row.id,
            "event_type": row.event_type,
            "title": row.title,
            "start_date": row.start_date,
            "end_date": row.end_date,
            "markets": row.markets,
            "segments": row.segments,
            "status": row.status,
            "starts_at": row.starts_at,
            "metadata": row.details,
        }
    )


def override_from_row(row: MarketOverride) -> Override:
    return Override(
        id=row.id,
        day=row.day,
        segments=tuple(row.segments or ()),
        action=row.action,
        reason=row.reason,
        sessions=tuple(Session.from_dict(item) for item in row.sessions or ()),
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def load_calendar(db: AsyncSession, start: date, end: date) -> Calendar:
    hours = await load_hours(db)
    rows = await db.scalars(
        select(CalendarEvent).where(
            CalendarEvent.event_type != EXPIRY,
            CalendarEvent.end_date >= start,
            CalendarEvent.start_date <= end,
        )
    )
    events = [event for event in map(event_from_row, rows) if event is not None]
    overrides = await db.scalars(
        select(MarketOverride).where(MarketOverride.day >= start, MarketOverride.day <= end)
    )
    status = await load_setting(db, SYNC_KEY)
    return Calendar(
        hours,
        events,
        [override_from_row(row) for row in overrides],
        start=start,
        end=end,
        synced_at=parse_moment(status.get("last_success_at")),
    )


async def current_calendar(db: AsyncSession, now: datetime | None = None) -> Calendar:
    today = ist_today(now)
    return await load_calendar(db, today - timedelta(days=HISTORY_DAYS), today + timedelta(days=SEARCH_DAYS))


async def snapshot(db: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    start, end = snapshot_window(ist_today(now))
    calendar = await load_calendar(db, start, end)
    return calendar.snapshot(start, end)


async def sync_status(db: AsyncSession) -> dict[str, Any]:
    return await load_setting(db, SYNC_KEY)
