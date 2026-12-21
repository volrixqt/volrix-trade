from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Strategy


async def account_ids(db: AsyncSession) -> ScalarResult[int]:
    return await db.scalars(select(BrokerAccount.id))


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def running_strategy_ids(db: AsyncSession) -> ScalarResult[int]:
    return await db.scalars(select(Strategy.id).where(Strategy.desired_state == "running"))
