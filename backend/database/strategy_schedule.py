from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import Result, ScalarResult, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.streams.delta import DELTA_CRYPTO

from ..models import (
    BrokerAccount,
    CalendarEvent,
    Strategy,
    StrategyAccount,
    StrategyDayOverride,
    StreamSelection,
)


async def strategy_by_id(db: AsyncSession, strategy_id: int) -> Strategy | None:
    return await db.get(Strategy, strategy_id)


async def strategies_by_name(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).order_by(Strategy.name))


async def strategy_ids(db: AsyncSession) -> ScalarResult[int]:
    return await db.scalars(select(Strategy.id))


async def all_links(db: AsyncSession) -> ScalarResult[StrategyAccount]:
    return await db.scalars(select(StrategyAccount))


async def account_brokers(db: AsyncSession) -> Result[Any]:
    return await db.execute(select(BrokerAccount.id, BrokerAccount.broker))


async def auto_login_accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).where(BrokerAccount.auto_login_enabled.is_(True)))


async def enabled_delta_selection_id(db: AsyncSession) -> int | None:
    return await db.scalar(
        select(StreamSelection.id).where(
            StreamSelection.enabled.is_(True), StreamSelection.kind == DELTA_CRYPTO
        )
    )


async def events_between(db: AsyncSession, first: date, last: date) -> ScalarResult[CalendarEvent]:
    return await db.scalars(
        select(CalendarEvent).where(CalendarEvent.start_date <= last, CalendarEvent.end_date >= first)
    )


async def overrides_between(db: AsyncSession, first: date, last: date) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(
        select(StrategyDayOverride).where(StrategyDayOverride.day >= first, StrategyDayOverride.day <= last)
    )


async def overrides_of_strategies(
    db: AsyncSession, strategy_ids: list[int], first: date, last: date
) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(
        select(StrategyDayOverride).where(
            StrategyDayOverride.strategy_id.in_(strategy_ids),
            StrategyDayOverride.day >= first,
            StrategyDayOverride.day <= last,
        )
    )


async def overrides_of(
    db: AsyncSession, strategy_id: int, first: date, last: date
) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(
        select(StrategyDayOverride).where(
            StrategyDayOverride.strategy_id == strategy_id,
            StrategyDayOverride.day >= first,
            StrategyDayOverride.day <= last,
        )
    )


async def overrides_on(
    db: AsyncSession, day: date, strategy_ids: list[int]
) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(
        select(StrategyDayOverride).where(
            StrategyDayOverride.day == day, StrategyDayOverride.strategy_id.in_(strategy_ids)
        )
    )


async def overrides_on_days(
    db: AsyncSession, strategy_id: int, days: list[date]
) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(
        select(StrategyDayOverride).where(
            StrategyDayOverride.strategy_id == strategy_id, StrategyDayOverride.day.in_(days)
        )
    )


async def override_on(db: AsyncSession, strategy_id: int, day: date) -> StrategyDayOverride | None:
    return await db.scalar(
        select(StrategyDayOverride).where(
            StrategyDayOverride.strategy_id == strategy_id, StrategyDayOverride.day == day
        )
    )


async def overrides_from(db: AsyncSession, day: date) -> ScalarResult[StrategyDayOverride]:
    return await db.scalars(select(StrategyDayOverride).where(StrategyDayOverride.day >= day))


def add_override(db: AsyncSession, row: StrategyDayOverride) -> None:
    db.add(row)


async def delete_override(db: AsyncSession, row: StrategyDayOverride) -> None:
    await db.delete(row)


async def delete_override_on(db: AsyncSession, strategy_id: int, day: date) -> None:
    await db.execute(
        delete(StrategyDayOverride).where(
            StrategyDayOverride.strategy_id == strategy_id, StrategyDayOverride.day == day
        )
    )


async def delete_overrides_on(db: AsyncSession, day: date, strategy_ids: list[int]) -> None:
    await db.execute(
        delete(StrategyDayOverride).where(
            StrategyDayOverride.day == day, StrategyDayOverride.strategy_id.in_(strategy_ids)
        )
    )


async def delete_overrides_before(db: AsyncSession, day: date) -> None:
    await db.execute(delete(StrategyDayOverride).where(StrategyDayOverride.day < day))
