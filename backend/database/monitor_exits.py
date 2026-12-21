from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Leg


async def open_legs(db: AsyncSession, strategy_id: int | None) -> ScalarResult[Leg]:
    stmt = select(Leg).where(Leg.final.is_(False))
    if strategy_id is not None:
        stmt = stmt.where(Leg.strategy_id == str(strategy_id))
    return await db.scalars(stmt)
