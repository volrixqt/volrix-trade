from __future__ import annotations

from datetime import date

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Leg, Order, Strategy


async def strategies_by_name(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).order_by(Strategy.name))


async def legs_of_day_or_open(db: AsyncSession, today: date) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where((Leg.trade_date == today) | (Leg.final.is_(False))))


async def open_orders(db: AsyncSession) -> ScalarResult[Order]:
    return await db.scalars(select(Order).where(Order.final.is_(False)))
