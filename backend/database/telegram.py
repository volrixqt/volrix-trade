from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Update


async def pending_updates(db: AsyncSession, limit: int) -> ScalarResult[Update]:
    return await db.scalars(
        select(Update)
        .where(Update.telegram_status == "pending")
        .order_by(Update.created_at, Update.id)
        .limit(limit)
    )


async def accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount))


async def update_by_id(db: AsyncSession, update_id: int) -> Update | None:
    return await db.get(Update, update_id)
