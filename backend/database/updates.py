from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Result, Row, ScalarResult, and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Setting, Update
from .session import utcnow


async def load_setting(db: AsyncSession, key: str) -> dict[str, Any]:
    row = await db.get(Setting, key)
    if row is None:
        return {}
    try:
        value = json.loads(row.value)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def save_setting(db: AsyncSession, key: str, value: dict[str, Any]) -> None:
    row = await db.get(Setting, key)
    text = json.dumps(value, separators=(",", ":"))
    if row is None:
        db.add(Setting(key=key, value=text, updated_at=utcnow()))
    else:
        row.value = text
        row.updated_at = utcnow()


async def latest_with_key(db: AsyncSession, dedupe_key: str, since: datetime) -> Update | None:
    return await db.scalar(
        select(Update)
        .where(Update.dedupe_key == dedupe_key, Update.created_at >= since)
        .order_by(Update.created_at.desc(), Update.id.desc())
        .limit(1)
    )


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


def add_update(db: AsyncSession, row: Update) -> None:
    db.add(row)


async def delete_updates_before(db: AsyncSession, cutoff: datetime) -> Result[Any]:
    return await db.execute(delete(Update).where(Update.created_at < cutoff))


async def unread_by_level(db: AsyncSession) -> Sequence[Row[Any]]:
    return (
        await db.execute(
            select(Update.level, func.count()).where(Update.read_at.is_(None)).group_by(Update.level)
        )
    ).all()


async def updates_page(
    db: AsyncSession,
    levels: list[str],
    categories: list[str],
    unread: bool,
    account_id: int | None,
    before: int | None,
    limit: int,
) -> ScalarResult[Update]:
    stmt = select(Update)
    if levels:
        stmt = stmt.where(Update.level.in_(levels))
    if categories:
        stmt = stmt.where(Update.category.in_(categories))
    if unread:
        stmt = stmt.where(Update.read_at.is_(None))
    if account_id is not None:
        stmt = stmt.where(Update.account_id == account_id)
    if before is not None:
        anchor = await db.get(Update, before)
        if anchor is None:
            stmt = stmt.where(Update.id < before)
        else:
            stmt = stmt.where(
                or_(
                    Update.created_at < anchor.created_at,
                    and_(Update.created_at == anchor.created_at, Update.id < anchor.id),
                )
            )
    return await db.scalars(stmt.order_by(Update.created_at.desc(), Update.id.desc()).limit(limit + 1))


async def accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount))


async def mark_read(db: AsyncSession, every: bool, ids: list[int], read_at: datetime) -> Result[Any]:
    stmt = update(Update).where(Update.read_at.is_(None))
    if not every:
        stmt = stmt.where(Update.id.in_(ids))
    return await db.execute(stmt.values(read_at=read_at))
