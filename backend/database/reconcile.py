from __future__ import annotations

from datetime import date

from sqlalchemy import Result, ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ChildOrder, Leg, Order, Strategy


async def orders_of_day(db: AsyncSession, account_ids: list[int], day: date) -> ScalarResult[Order]:
    return await db.scalars(
        select(Order)
        .where(Order.account_id.in_(account_ids), Order.trade_date == day)
        .order_by(Order.created_at)
    )


async def children_of(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[ChildOrder]:
    return await db.scalars(
        select(ChildOrder).where(ChildOrder.intent_id.in_(intent_ids)).order_by(ChildOrder.seq)
    )


async def leg_names_of(db: AsyncSession, uids: list[str]) -> Result:
    return await db.execute(select(Leg.uid, Leg.name, Leg.leg_id).where(Leg.uid.in_(uids)))


async def strategy_names(db: AsyncSession) -> Result:
    return await db.execute(select(Strategy.id, Strategy.name))


async def open_legs(db: AsyncSession) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where(Leg.final.is_(False)))


async def products_of(db: AsyncSession, intent_ids: list[str]) -> Result:
    return await db.execute(select(Order.intent_id, Order.product).where(Order.intent_id.in_(intent_ids)))
