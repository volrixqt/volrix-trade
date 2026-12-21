from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import date

from sqlalchemy import ScalarResult, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import CalendarEvent
from .calendar_store import EXPIRY


async def delete_expiries_not_in(db: AsyncSession, today: date, end: date, ids: Collection[str]) -> None:
    await db.execute(
        delete(CalendarEvent).where(
            CalendarEvent.event_type == EXPIRY,
            CalendarEvent.start_date > today,
            CalendarEvent.start_date <= end,
            CalendarEvent.id.not_in(ids),
        )
    )


async def delete_events(db: AsyncSession, ids: Collection[str]) -> None:
    await db.execute(delete(CalendarEvent).where(CalendarEvent.id.in_(ids)))


async def delete_events_between(db: AsyncSession, kinds: Collection[str], start: date, end: date) -> None:
    await db.execute(
        delete(CalendarEvent).where(
            CalendarEvent.event_type.in_(kinds),
            CalendarEvent.end_date >= start,
            CalendarEvent.start_date <= end,
        )
    )


async def count_events_between(db: AsyncSession, kinds: Collection[str], start: date, end: date) -> int:
    return await db.scalar(
        select(func.count()).select_from(CalendarEvent).where(
            CalendarEvent.event_type.in_(kinds),
            CalendarEvent.end_date >= start,
            CalendarEvent.start_date <= end,
        )
    ) or 0


def add_events(db: AsyncSession, rows: Iterable[CalendarEvent]) -> None:
    db.add_all(rows)


async def expiries_between(db: AsyncSession, start: date, end: date) -> ScalarResult[CalendarEvent]:
    return await db.scalars(
        select(CalendarEvent).where(
            CalendarEvent.event_type == EXPIRY,
            CalendarEvent.start_date >= start,
            CalendarEvent.start_date <= end,
        )
    )
