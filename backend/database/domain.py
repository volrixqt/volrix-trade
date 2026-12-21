from __future__ import annotations

from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Setting, User


async def delete_setting(db: AsyncSession, key: str) -> None:
    await db.execute(delete(Setting).where(Setting.key == key))


async def user_exists(db: AsyncSession, user_id: int) -> bool | None:
    return await db.scalar(select(exists().where(User.id == user_id)))


def add_setting(db: AsyncSession, row: Setting) -> None:
    db.add(row)
