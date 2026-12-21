from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy import Result, Row, ScalarResult, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, ChildOrder, Leg, Order, Setting, Strategy, StrategyTrade


async def setting_by_key(db: AsyncSession, key: str) -> Setting | None:
    return await db.get(Setting, key)


def add_setting(db: AsyncSession, row: Setting) -> None:
    db.add(row)


async def trades_matching(
    db: AsyncSession,
    strategy_id: int | None,
    account_id: int | None,
    mode: str | None,
    start: date | None,
    end: date | None,
    offset: int = 0,
) -> list[StrategyTrade]:
    query = select(StrategyTrade)
    if strategy_id is not None:
        query = query.where(StrategyTrade.strategy_id == strategy_id)
    if account_id is not None:
        query = query.where(StrategyTrade.account_id == account_id)
    if mode is not None:
        query = query.where(StrategyTrade.mode == mode)
    if start is not None:
        query = query.where(StrategyTrade.exit_date >= start)
    if end is not None:
        query = query.where(StrategyTrade.exit_date <= end)
    query = query.order_by(StrategyTrade.exit_at, StrategyTrade.id)
    if offset > 0:
        query = query.offset(offset)
    return list((await db.execute(query)).scalars())


async def trade_by_id(db: AsyncSession, trade_id: int) -> StrategyTrade | None:
    return await db.get(StrategyTrade, trade_id)


async def trade_keys(db: AsyncSession) -> Sequence[Row[tuple[str, int]]]:
    return (await db.execute(select(StrategyTrade.leg_uid, StrategyTrade.account_id))).all()


async def trade_scopes(db: AsyncSession) -> Sequence[Row[tuple[int, str, int, str, str]]]:
    return (
        await db.execute(
            select(
                StrategyTrade.strategy_id,
                StrategyTrade.strategy_name,
                StrategyTrade.account_id,
                StrategyTrade.mode,
                StrategyTrade.currency,
            )
        )
    ).all()


async def trades(db: AsyncSession) -> ScalarResult[StrategyTrade]:
    return (await db.execute(select(StrategyTrade))).scalars()


async def trades_of_account(db: AsyncSession, account_id: int) -> ScalarResult[StrategyTrade]:
    return (await db.execute(select(StrategyTrade).where(StrategyTrade.account_id == account_id))).scalars()


async def trades_of_legs(db: AsyncSession, leg_uids: list[str]) -> ScalarResult[StrategyTrade]:
    return (await db.execute(select(StrategyTrade).where(StrategyTrade.leg_uid.in_(leg_uids)))).scalars()


async def trade_of(db: AsyncSession, leg_uid: str, account_id: int) -> StrategyTrade | None:
    return (
        await db.execute(
            select(StrategyTrade).where(StrategyTrade.leg_uid == leg_uid, StrategyTrade.account_id == account_id)
        )
    ).scalar_one_or_none()


def add_trade(db: AsyncSession, row: StrategyTrade) -> None:
    db.add(row)


async def delete_trade(db: AsyncSession, row: StrategyTrade) -> None:
    await db.delete(row)


async def final_legs(db: AsyncSession) -> ScalarResult[Leg]:
    return (await db.execute(select(Leg).where(Leg.final.is_(True)))).scalars()


async def final_legs_to_build(db: AsyncSession, today: date, since: datetime) -> ScalarResult[Leg]:
    broker = func.json_extract(StrategyTrade.recon, "$.broker.state")
    stale = (
        select(StrategyTrade.id)
        .where(
            StrategyTrade.leg_uid == Leg.uid,
            or_(
                StrategyTrade.leg_version != Leg.version,
                broker == "pending",
                and_(StrategyTrade.exit_date == today, broker == "unavailable"),
            ),
        )
        .exists()
    )
    unbuilt = ~select(StrategyTrade.id).where(StrategyTrade.leg_uid == Leg.uid).exists()
    changed = or_(Leg.trade_date >= today, Leg.updated_at >= since, stale, unbuilt)
    return (await db.execute(select(Leg).where(Leg.final.is_(True), changed))).scalars()


async def leg_by_uid(db: AsyncSession, leg_uid: str) -> Leg | None:
    return await db.get(Leg, leg_uid)


async def legs_open_recent_or_in(db: AsyncSession, since: date, manual: list[str]) -> Result[tuple[Leg]]:
    conditions = [Leg.final.is_(False), Leg.trade_date >= since]
    if manual:
        conditions.append(Leg.uid.in_(manual))
    return await db.execute(select(Leg).where(or_(*conditions)))


async def strategies(db: AsyncSession) -> ScalarResult[Strategy]:
    return (await db.execute(select(Strategy))).scalars()


async def accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return (await db.execute(select(BrokerAccount))).scalars()


async def accounts_by_label(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return (await db.execute(select(BrokerAccount).order_by(BrokerAccount.label))).scalars()


async def accounts_in(db: AsyncSession, account_ids: list[int]) -> ScalarResult[BrokerAccount]:
    return (await db.execute(select(BrokerAccount).where(BrokerAccount.id.in_(account_ids)))).scalars()


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def orders_by_intent(db: AsyncSession, intents: list[str]) -> ScalarResult[Order]:
    return (await db.execute(select(Order).where(Order.intent_id.in_(intents)))).scalars()


async def filled_child_counts(db: AsyncSession, intents: list[str]) -> Result[tuple[str, int]]:
    return await db.execute(
        select(ChildOrder.intent_id, func.count())
        .where(ChildOrder.intent_id.in_(intents), ChildOrder.filled_qty > 0)
        .group_by(ChildOrder.intent_id)
    )
