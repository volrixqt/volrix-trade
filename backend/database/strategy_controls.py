from __future__ import annotations

from typing import Any

from sqlalchemy import Result, ScalarResult, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Leg, Strategy


async def strategy_by_id(db: AsyncSession, strategy_id: int) -> Strategy | None:
    return await db.get(Strategy, strategy_id)


async def all_strategies(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy))


async def strategies_by_ids(db: AsyncSession, ids: list[int]) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).where(Strategy.id.in_(ids)))


async def running_strategies(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).where(Strategy.desired_state == "running"))


async def open_legs_of(db: AsyncSession, strategy_id: int) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where(Leg.strategy_id == str(strategy_id), Leg.final.is_(False)))


async def open_leg_counts(db: AsyncSession, ids: list[int]) -> Result[Any]:
    return await db.execute(
        select(Leg.strategy_id, func.count())
        .where(Leg.final.is_(False), Leg.strategy_id.in_([str(i) for i in ids]))
        .group_by(Leg.strategy_id)
    )


async def account_ids(db: AsyncSession) -> ScalarResult[int]:
    return await db.scalars(select(BrokerAccount.id))


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)
