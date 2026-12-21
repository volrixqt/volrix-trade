from __future__ import annotations

from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ApiToken, Setting, User


async def setting_by_key(db: AsyncSession, key: str) -> Setting | None:
    return await db.get(Setting, key)


async def token_by_hash(db: AsyncSession, token_hash: str) -> ApiToken | None:
    return await db.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))


async def user_by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)


async def user_exists(db: AsyncSession, user_id: int) -> bool | None:
    return await db.scalar(select(exists().where(User.id == user_id)))


def add_user(db: AsyncSession, user: User) -> None:
    db.add(user)


async def delete_setting(db: AsyncSession, key: str) -> None:
    await db.execute(delete(Setting).where(Setting.key == key))


async def user_by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == email))
