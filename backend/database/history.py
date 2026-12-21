from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import Result, ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Leg


async def open_legs_of(db: AsyncSession, strategy_ids: Collection[str]) -> Result[tuple[str, str]]:
    return await db.execute(
        select(Leg.strategy_id, Leg.instrument).where(Leg.final.is_(False), Leg.strategy_id.in_(strategy_ids))
    )


async def accounts_by_id(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).order_by(BrokerAccount.id))
