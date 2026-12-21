from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import ScalarResult, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    BrokerAccount,
    StaticIp,
    Strategy,
    StreamSelection,
    StreamSelectionAccount,
    StreamUniverse,
)


async def _account_ids(db: AsyncSession) -> dict[int, list[int]]:
    rows = (
        await db.execute(select(StreamSelectionAccount).order_by(StreamSelectionAccount.position))
    ).scalars()
    out: dict[int, list[int]] = {}
    for row in rows:
        out.setdefault(row.selection_id, []).append(row.account_id)
    return out


async def stored_selections(db: AsyncSession) -> list[tuple[StreamSelection, list[int]]]:
    rows = (
        await db.scalars(select(StreamSelection).order_by(StreamSelection.position, StreamSelection.id))
    ).all()
    accounts = await _account_ids(db)
    return [(row, accounts.get(row.id, [])) for row in rows]


async def _set_accounts(db: AsyncSession, selection_id: int, accounts: tuple[int, ...]) -> None:
    await db.execute(
        delete(StreamSelectionAccount).where(StreamSelectionAccount.selection_id == selection_id)
    )
    for position, account_id in enumerate(accounts):
        db.add(StreamSelectionAccount(selection_id=selection_id, account_id=account_id, position=position))


async def selection_by_id(db: AsyncSession, selection_id: int) -> StreamSelection | None:
    return await db.get(StreamSelection, selection_id)


async def max_position(db: AsyncSession) -> int | None:
    return await db.scalar(select(func.max(StreamSelection.position)))


def add_selection(db: AsyncSession, row: StreamSelection) -> None:
    db.add(row)


async def delete_selection_row(db: AsyncSession, row: StreamSelection) -> None:
    await db.delete(row)


async def account_brokers(db: AsyncSession) -> Sequence[tuple[int, str]]:
    return (await db.execute(select(BrokerAccount.id, BrokerAccount.broker))).tuples().all()


async def accounts_in_order(db: AsyncSession) -> Sequence[BrokerAccount]:
    return (await db.scalars(select(BrokerAccount).order_by(BrokerAccount.id))).all()


async def static_ips(db: AsyncSession) -> Sequence[StaticIp]:
    return (await db.scalars(select(StaticIp))).all()


async def strategies_wanted(db: AsyncSession, states: Sequence[str]) -> ScalarResult[Strategy]:
    return await db.scalars(
        select(Strategy).where(or_(Strategy.state.in_(states), Strategy.desired_state == "running"))
    )


async def universes(db: AsyncSession) -> Sequence[StreamUniverse]:
    return (await db.scalars(select(StreamUniverse))).all()


async def universes_not_of_kind(db: AsyncSession, kind: str) -> Sequence[StreamUniverse]:
    return (await db.scalars(select(StreamUniverse).where(StreamUniverse.kind != kind))).all()


async def universe_keys(db: AsyncSession) -> Sequence[str]:
    return (await db.scalars(select(StreamUniverse.key))).all()


async def universe_by_key(db: AsyncSession, key: str) -> StreamUniverse | None:
    return await db.get(StreamUniverse, key)


async def universe_key_named(db: AsyncSession, name: str) -> str | None:
    return await db.scalar(select(StreamUniverse.key).where(func.lower(StreamUniverse.name) == name.lower()))


def add_universe(db: AsyncSession, row: StreamUniverse) -> None:
    db.add(row)


async def delete_universe_row(db: AsyncSession, row: StreamUniverse) -> None:
    await db.delete(row)
