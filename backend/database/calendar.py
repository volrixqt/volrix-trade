from __future__ import annotations

from datetime import date

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.scheduling.market_calendar import CLOSE

from ..models import BrokerAccount, MarketOverride


async def auto_login_accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).where(BrokerAccount.auto_login_enabled.is_(True)))


async def overrides_since(db: AsyncSession, day: date) -> ScalarResult[MarketOverride]:
    return await db.scalars(
        select(MarketOverride).where(MarketOverride.day >= day).order_by(MarketOverride.day, MarketOverride.id)
    )


async def overrides_on(db: AsyncSession, day: date) -> ScalarResult[MarketOverride]:
    return await db.scalars(select(MarketOverride).where(MarketOverride.day == day))


async def overrides_listed(db: AsyncSession, since: date | None) -> ScalarResult[MarketOverride]:
    stmt = select(MarketOverride).order_by(MarketOverride.day, MarketOverride.id)
    if since is not None:
        stmt = stmt.where(MarketOverride.day >= since)
    return await db.scalars(stmt)


async def override_by_id(db: AsyncSession, override_id: int) -> MarketOverride | None:
    return await db.get(MarketOverride, override_id)


async def entries_on(db: AsyncSession, day: date) -> ScalarResult[MarketOverride]:
    return await db.scalars(
        select(MarketOverride).where(MarketOverride.day == day, MarketOverride.action != CLOSE)
    )


def add_override(db: AsyncSession, row: MarketOverride) -> None:
    db.add(row)


async def delete_override(db: AsyncSession, row: MarketOverride) -> None:
    await db.delete(row)
