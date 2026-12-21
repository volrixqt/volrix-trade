from __future__ import annotations

from datetime import date

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import MarketOverride


async def overrides_on(db: AsyncSession, day: date) -> ScalarResult[MarketOverride]:
    return await db.scalars(select(MarketOverride).where(MarketOverride.day == day))


async def delete_override(db: AsyncSession, row: MarketOverride) -> None:
    await db.delete(row)


def add_override(db: AsyncSession, row: MarketOverride) -> None:
    db.add(row)
