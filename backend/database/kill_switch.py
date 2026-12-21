from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Leg, Strategy, StrategyAccount


async def accounts_by_label(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).order_by(BrokerAccount.label))


async def strategies(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy))


async def enabled_links(db: AsyncSession) -> ScalarResult[StrategyAccount]:
    return await db.scalars(select(StrategyAccount).where(StrategyAccount.enabled.is_(True)))


async def open_legs(db: AsyncSession) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where(Leg.final.is_(False)))


async def links_of(
    db: AsyncSession, strategy_id: int, account_ids: list[int]
) -> ScalarResult[StrategyAccount]:
    return await db.scalars(
        select(StrategyAccount).where(
            StrategyAccount.strategy_id == strategy_id,
            StrategyAccount.account_id.in_(account_ids),
        )
    )


async def strategy_by_id(db: AsyncSession, strategy_id: int) -> Strategy | None:
    return await db.get(Strategy, strategy_id)
