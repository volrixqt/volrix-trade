from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Result, ScalarResult, and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Setting, Strategy, VolrixAccount, VolrixChatAction, VolrixImport


async def setting_by_key(db: AsyncSession, key: str) -> Setting | None:
    return await db.get(Setting, key)


async def settings_with_prefix(db: AsyncSession, prefix: str) -> Sequence[Setting]:
    return (await db.scalars(select(Setting).where(Setting.key.startswith(prefix)))).all()


def add_setting(db: AsyncSession, row: Setting) -> None:
    db.add(row)


async def delete_setting(db: AsyncSession, row: Setting) -> None:
    await db.delete(row)


async def accounts(db: AsyncSession) -> Sequence[VolrixAccount]:
    return (await db.scalars(select(VolrixAccount).order_by(VolrixAccount.id))).all()


async def account_by_id(db: AsyncSession, account_id: int) -> VolrixAccount | None:
    return await db.get(VolrixAccount, account_id)


async def account_by_sub(db: AsyncSession, sub: str) -> VolrixAccount | None:
    return await db.scalar(select(VolrixAccount).where(VolrixAccount.sub == sub))


async def accounts_with_chat_on(
    db: AsyncSession, off: str, stopped: str, resumable_note: str
) -> Sequence[VolrixAccount]:
    return (
        await db.scalars(
            select(VolrixAccount).where(
                VolrixAccount.chat_mode != off,
                or_(
                    VolrixAccount.chat_stop.is_(None),
                    and_(VolrixAccount.chat_stop == stopped, VolrixAccount.chat_note == resumable_note),
                ),
                VolrixAccount.last_error.is_(None),
            )
        )
    ).all()


def add_account(db: AsyncSession, row: VolrixAccount) -> None:
    db.add(row)


async def delete_account(db: AsyncSession, row: VolrixAccount) -> None:
    await db.delete(row)


async def count_chat_actions(db: AsyncSession, account_id: int | None) -> int | None:
    where = [VolrixChatAction.account_id == account_id] if account_id is not None else []
    return await db.scalar(select(func.count()).select_from(VolrixChatAction).where(*where))


async def chat_actions(
    db: AsyncSession, account_id: int | None, limit: int, offset: int
) -> ScalarResult[VolrixChatAction]:
    where = [VolrixChatAction.account_id == account_id] if account_id is not None else []
    return await db.scalars(
        select(VolrixChatAction).where(*where).order_by(VolrixChatAction.id.desc()).limit(limit).offset(offset)
    )


def add_chat_action(db: AsyncSession, row: VolrixChatAction) -> None:
    db.add(row)


async def delete_chat_actions_before(db: AsyncSession, last_id: int, before: datetime) -> Result:
    return await db.execute(
        delete(VolrixChatAction).where(
            VolrixChatAction.id <= last_id,
            VolrixChatAction.at < before,
        )
    )


async def imports_of(db: AsyncSession, volrix_ids: list[str]) -> Result[tuple[str, int, int, str]]:
    return await db.execute(
        select(VolrixImport.volrix_id, VolrixImport.revision, Strategy.id, Strategy.name)
        .join(Strategy, Strategy.id == VolrixImport.strategy_id)
        .where(VolrixImport.volrix_id.in_(volrix_ids))
        .order_by(VolrixImport.imported_at)
    )


async def delete_imports_of_strategy(db: AsyncSession, strategy_id: int) -> Result:
    return await db.execute(delete(VolrixImport).where(VolrixImport.strategy_id == strategy_id))


def add_import(db: AsyncSession, row: VolrixImport) -> None:
    db.add(row)


async def strategy_names(db: AsyncSession) -> Sequence[str]:
    return (await db.scalars(select(Strategy.name))).all()
