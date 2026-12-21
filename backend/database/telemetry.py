from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount


async def account_brokers(db: AsyncSession) -> ScalarResult[str]:
    return await db.scalars(select(BrokerAccount.broker))
