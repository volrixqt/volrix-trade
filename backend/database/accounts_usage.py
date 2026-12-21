from __future__ import annotations

from sqlalchemy import Result, ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Leg, Order, Strategy, StrategyAccount


async def strategy_links_of(db: AsyncSession, account_id: int) -> Result:
    return await db.execute(
        select(Strategy.name, Strategy.desired_state, Strategy.state, StrategyAccount.enabled)
        .join(StrategyAccount, StrategyAccount.strategy_id == Strategy.id)
        .where(StrategyAccount.account_id == account_id)
        .order_by(Strategy.name)
    )


async def strategy_names(db: AsyncSession) -> Result:
    return await db.execute(select(Strategy.id, Strategy.name))


async def open_legs(db: AsyncSession) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where(Leg.final.is_(False)).order_by(Leg.trade_date, Leg.uid))


async def open_orders_of(db: AsyncSession, account_id: int) -> ScalarResult[Order]:
    return await db.scalars(
        select(Order).where(Order.account_id == account_id, Order.final.is_(False)).order_by(Order.id)
    )
