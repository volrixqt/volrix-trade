from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import User


async def user_by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)
