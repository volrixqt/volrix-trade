from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount


async def accounts_by_ids(db: AsyncSession, ids: list[int]) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).where(BrokerAccount.id.in_(ids)))
