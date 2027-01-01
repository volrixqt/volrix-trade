from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import Result, Row, ScalarResult, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Strategy, StrategyPnl, StrategyRun


async def minute_rows(db: AsyncSession, where: list[Any], first: date, last: date) -> Result:
    return await db.execute(
        select(
            StrategyPnl.strategy_id,
            StrategyPnl.account_id,
            StrategyPnl.day,
            StrategyPnl.minute,
            StrategyPnl.booked,
            StrategyPnl.open,
            StrategyPnl.total,
            StrategyPnl.open_legs,
            StrategyPnl.currency,
            StrategyPnl.day_booked,
            StrategyPnl.day_open,
        )
        .where(*where, StrategyPnl.day >= first, StrategyPnl.day <= last)
        .order_by(StrategyPnl.day, StrategyPnl.minute)
    )


async def day_end_rows(db: AsyncSession, where: list[Any], lower: date, upper: date) -> Result:
    bounds = (
        select(
            StrategyPnl.strategy_id.label("strategy_id"),
            StrategyPnl.account_id.label("account_id"),
            func.min(StrategyPnl.minute).label("first"),
            func.max(StrategyPnl.minute).label("last"),
        )
        .where(*where, StrategyPnl.day >= lower, StrategyPnl.day < upper)
        .group_by(StrategyPnl.strategy_id, StrategyPnl.account_id, StrategyPnl.day)
        .subquery()
    )
    return await db.execute(
        select(
            StrategyPnl.strategy_id,
            StrategyPnl.account_id,
            StrategyPnl.day,
            StrategyPnl.minute,
            StrategyPnl.booked,
            StrategyPnl.open,
            StrategyPnl.total,
            StrategyPnl.open_legs,
            StrategyPnl.currency,
            StrategyPnl.day_booked,
            StrategyPnl.day_open,
        )
        .join(
            bounds,
            and_(
                StrategyPnl.strategy_id == bounds.c.strategy_id,
                StrategyPnl.account_id == bounds.c.account_id,
                or_(StrategyPnl.minute == bounds.c.first, StrategyPnl.minute == bounds.c.last),
            ),
        )
        .where(*where)
    )


async def earliest_day_before(db: AsyncSession, where: list[Any], first: date) -> date | None:
    return await db.scalar(select(func.min(StrategyPnl.day)).where(*where, StrategyPnl.day < first))


async def earliest_day_until(db: AsyncSession, where: list[Any], last: date) -> date | None:
    return await db.scalar(select(func.min(StrategyPnl.day)).where(*where, StrategyPnl.day <= last))


async def recent_days(db: AsyncSession, where: list[Any], last: date, count: int) -> ScalarResult[date]:
    return await db.scalars(
        select(StrategyPnl.day)
        .where(*where, StrategyPnl.day <= last)
        .group_by(StrategyPnl.day)
        .order_by(StrategyPnl.day.desc())
        .limit(count)
    )


async def days_before(db: AsyncSession, last: date, count: int) -> ScalarResult[date]:
    return await db.scalars(
        select(StrategyPnl.day)
        .where(StrategyPnl.day < last)
        .group_by(StrategyPnl.day)
        .order_by(StrategyPnl.day.desc())
        .limit(count)
    )


async def scope_spans(db: AsyncSession) -> Result:
    return await db.execute(
        select(
            StrategyPnl.strategy_id,
            StrategyPnl.account_id,
            StrategyPnl.currency,
            func.min(StrategyPnl.day),
            func.max(StrategyPnl.day),
        ).group_by(StrategyPnl.strategy_id, StrategyPnl.account_id, StrategyPnl.currency)
    )


async def accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount))


async def broker_of_account(db: AsyncSession, account_id: int | None) -> str | None:
    return await db.scalar(select(BrokerAccount.broker).where(BrokerAccount.id == account_id))


async def strategy_names(db: AsyncSession) -> Sequence[Row[tuple[int, str]]]:
    return (await db.execute(select(Strategy.id, Strategy.name))).all()


async def run_by_id(db: AsyncSession, run_id: str) -> StrategyRun | None:
    return await db.get(StrategyRun, run_id)
