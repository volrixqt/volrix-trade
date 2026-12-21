from __future__ import annotations

from datetime import datetime

from sqlalchemy import ScalarResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ApiToken


async def tokens_of(db: AsyncSession, user_id: int) -> ScalarResult[ApiToken]:
    return await db.scalars(select(ApiToken).where(ApiToken.user_id == user_id).order_by(ApiToken.id))


async def token_ids_of(db: AsyncSession, user_id: int) -> ScalarResult[int]:
    return await db.scalars(select(ApiToken.id).where(ApiToken.user_id == user_id))


async def token_by_id(db: AsyncSession, token_id: int) -> ApiToken | None:
    return await db.get(ApiToken, token_id)


def add_token(db: AsyncSession, row: ApiToken) -> None:
    db.add(row)


async def delete_token(db: AsyncSession, row: ApiToken) -> None:
    await db.delete(row)


async def delete_tokens_of(db: AsyncSession, user_id: int) -> None:
    await db.execute(delete(ApiToken).where(ApiToken.user_id == user_id))


async def touch_token(db: AsyncSession, token_id: int, at: datetime) -> None:
    await db.execute(update(ApiToken).where(ApiToken.id == token_id).values(last_used_at=at))
