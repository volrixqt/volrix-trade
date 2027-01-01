from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CursorResult,
    Result,
    ScalarResult,
    and_,
    delete,
    func,
    literal_column,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.strategies.variables import continue_key, variables_key

from ..models import (
    BrokerAccount,
    ChildOrder,
    Leg,
    LegEvent,
    Order,
    Strategy,
    StrategyAccount,
    StrategyLog,
    StrategyPnl,
    StrategyRun,
)


async def strategy_by_id(db: AsyncSession, strategy_id: int) -> Strategy | None:
    return await db.get(Strategy, strategy_id)


async def all_strategies(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).order_by(Strategy.id))


async def strategy_id_by_name(db: AsyncSession, name: str) -> int | None:
    return await db.scalar(select(Strategy.id).where(Strategy.name == name))


async def strategy_names(db: AsyncSession, strategy_ids: Any) -> Result:
    return await db.execute(select(Strategy.id, Strategy.name).where(Strategy.id.in_(strategy_ids)))


async def strategy_states(db: AsyncSession, strategy_ids: Any) -> Result:
    return await db.execute(select(Strategy.id, Strategy.state).where(Strategy.id.in_(strategy_ids)))


def add_strategy_row(db: AsyncSession, row: Strategy) -> None:
    db.add(row)


async def delete_strategy_row(db: AsyncSession, row: Strategy) -> None:
    await db.delete(row)


async def strategies_to_run(db: AsyncSession) -> ScalarResult[Strategy]:
    return await db.scalars(select(Strategy).where(Strategy.desired_state == "running").order_by(Strategy.id))


async def mark_stopping(db: AsyncSession, strategy_id: int) -> None:
    await db.execute(
        update(Strategy)
        .where(Strategy.id == strategy_id, Strategy.state.in_(("starting", "running", "waiting")))
        .values(state="stopping")
    )


async def links_of(db: AsyncSession, strategy_ids: list[int]) -> ScalarResult[StrategyAccount]:
    return await db.scalars(
        select(StrategyAccount)
        .where(StrategyAccount.strategy_id.in_(strategy_ids))
        .order_by(StrategyAccount.position, StrategyAccount.account_id)
    )


async def links_of_strategy(db: AsyncSession, strategy_id: int) -> ScalarResult[StrategyAccount]:
    return await db.scalars(
        select(StrategyAccount)
        .where(StrategyAccount.strategy_id == strategy_id)
        .order_by(StrategyAccount.position, StrategyAccount.account_id)
    )


def add_link(db: AsyncSession, row: StrategyAccount) -> None:
    db.add(row)


async def delete_links(db: AsyncSession, strategy_id: int) -> None:
    await db.execute(delete(StrategyAccount).where(StrategyAccount.strategy_id == strategy_id))


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def account_brokers(db: AsyncSession) -> Result:
    return await db.execute(select(BrokerAccount.id, BrokerAccount.broker))


async def broker_accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount))


async def broker_account_ids(db: AsyncSession) -> ScalarResult[int]:
    return await db.scalars(select(BrokerAccount.id))


async def first_account_id_of_broker(db: AsyncSession, broker: str) -> int | None:
    return await db.scalar(
        select(BrokerAccount.id)
        .where(BrokerAccount.broker == broker)
        .order_by(BrokerAccount.id)
        .limit(1)
    )


async def run_by_id(db: AsyncSession, run_id: str) -> StrategyRun | None:
    return await db.get(StrategyRun, run_id)


async def latest_runs(db: AsyncSession, strategy_id: int) -> ScalarResult[StrategyRun]:
    return await db.scalars(
        select(StrategyRun)
        .where(StrategyRun.strategy_id == strategy_id)
        .order_by(StrategyRun.started_at.desc())
        .limit(50)
    )


def add_run(db: AsyncSession, row: StrategyRun) -> None:
    db.add(row)


async def delete_run(db: AsyncSession, run_id: str) -> None:
    await db.execute(delete(StrategyRun).where(StrategyRun.run_id == run_id))


async def delete_runs(db: AsyncSession, strategy_id: int) -> None:
    await db.execute(delete(StrategyRun).where(StrategyRun.strategy_id == strategy_id))


async def logs_after(
    db: AsyncSession, strategy_id: int, after_id: int, limit: int
) -> ScalarResult[StrategyLog]:
    return await db.scalars(
        select(StrategyLog)
        .where(StrategyLog.strategy_id == strategy_id)
        .where(StrategyLog.id > after_id)
        .order_by(StrategyLog.id)
        .limit(limit)
    )


async def latest_logs(
    db: AsyncSession, strategy_id: int, limit: int, before_id: int | None = None
) -> ScalarResult[StrategyLog]:
    query = select(StrategyLog).where(StrategyLog.strategy_id == strategy_id)
    if before_id is not None:
        query = query.where(StrategyLog.id < before_id)
    return await db.scalars(query.order_by(StrategyLog.id.desc()).limit(limit))


async def log_cutoff(db: AsyncSession, strategy_id: int, keep: int) -> int | None:
    return await db.scalar(
        select(StrategyLog.id)
        .where(StrategyLog.strategy_id == strategy_id)
        .order_by(StrategyLog.id.desc())
        .offset(keep)
        .limit(1)
    )


async def add_logs(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    await db.execute(insert(StrategyLog), rows)


async def delete_logs(db: AsyncSession, strategy_id: int) -> None:
    await db.execute(delete(StrategyLog).where(StrategyLog.strategy_id == strategy_id))


async def delete_logs_up_to(db: AsyncSession, strategy_id: int, cutoff: int) -> None:
    await db.execute(
        delete(StrategyLog).where(StrategyLog.strategy_id == strategy_id, StrategyLog.id <= cutoff)
    )


async def leg_by_uid(db: AsyncSession, uid: str) -> Leg | None:
    return await db.get(Leg, uid)


def add_leg(db: AsyncSession, row: Leg) -> None:
    db.add(row)


def recovery_filter(day: date):
    return or_(Leg.final.is_(False), and_(Leg.archived.is_(False), Leg.trade_date == day))


async def legs_to_recover(db: AsyncSession, day: date) -> ScalarResult[Leg]:
    return await db.scalars(select(Leg).where(recovery_filter(day)).order_by(Leg.trade_date, Leg.uid))


async def leg_snapshots_of_day(db: AsyncSession, day: date, day_start: datetime) -> ScalarResult[Any]:
    return await db.scalars(
        select(Leg.snapshot).where(
            (Leg.trade_date == day)
            | (Leg.final.is_(False))
            | (Leg.closed_at >= day_start)
        )
    )


async def legs_open_or_of_day(db: AsyncSession, strategy_keys: list[str], day: date) -> ScalarResult[Leg]:
    return await db.scalars(
        select(Leg).where(
            Leg.strategy_id.in_(strategy_keys),
            (Leg.final.is_(False)) | (Leg.trade_date == day),
        )
    )


async def listed_legs(
    db: AsyncSession,
    strategy_id: str | None,
    status_: str,
    on: date,
    today: date,
    limit: int,
    offset: int = 0,
) -> ScalarResult[Leg]:
    stmt = select(Leg)
    if strategy_id:
        stmt = stmt.where(Leg.strategy_id == strategy_id.strip())
    if status_ == "open":
        stmt = stmt.where(Leg.final.is_(False))
    elif status_ == "closed":
        stmt = stmt.where(Leg.final.is_(True), Leg.trade_date == on)
    elif on == today:
        stmt = stmt.where((Leg.trade_date == on) | (Leg.final.is_(False)))
    else:
        stmt = stmt.where(Leg.trade_date == on)
    stmt = stmt.order_by(Leg.trade_date.desc(), literal_column("legs.rowid").desc())
    if offset > 0:
        stmt = stmt.offset(offset)
    return await db.scalars(stmt.limit(limit))


async def saved_strategy_state(
    redis: Any, strategy_id: int | str
) -> tuple[bytes | str | None, bytes | str | None]:
    if redis is None:
        return None, None
    return await redis.get(variables_key(strategy_id)), await redis.get(continue_key(strategy_id))


async def unfinished_leg_count(db: AsyncSession, strategy_key: str) -> int | None:
    return await db.scalar(
        select(func.count()).select_from(Leg).where(Leg.strategy_id == strategy_key, Leg.final.is_(False))
    )


async def delete_legs(db: AsyncSession, strategy_key: str) -> None:
    await db.execute(delete(Leg).where(Leg.strategy_id == strategy_key))


async def events_of_leg(db: AsyncSession, uid: str) -> ScalarResult[LegEvent]:
    return await db.scalars(select(LegEvent).where(LegEvent.uid == uid).order_by(LegEvent.at, LegEvent.id))


async def add_leg_event(
    db: AsyncSession, uid: str, strategy_key: str, kind: str, message: Any, at: datetime, ref: str
) -> CursorResult:
    return await db.execute(
        insert(LegEvent)
        .values(
            uid=uid,
            strategy_id=strategy_key,
            kind=kind,
            message=message,
            at=at,
            ref=ref,
        )
        .on_conflict_do_nothing(index_elements=["ref"])
    )


async def delete_leg_events(db: AsyncSession, strategy_key: str) -> None:
    await db.execute(delete(LegEvent).where(LegEvent.strategy_id == strategy_key))


async def orders_of_intents_by_time(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[Order]:
    return await db.scalars(select(Order).where(Order.intent_id.in_(intent_ids)).order_by(Order.created_at))


async def child_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[str]:
    return await db.scalars(select(ChildOrder.intent_id).where(ChildOrder.intent_id.in_(intent_ids)))


async def orders_of_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[Order]:
    return await db.scalars(select(Order).where(Order.intent_id.in_(intent_ids)))


async def children_of_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[ChildOrder]:
    return await db.scalars(
        select(ChildOrder).where(ChildOrder.intent_id.in_(intent_ids)).order_by(ChildOrder.seq)
    )


async def pnl_points(
    db: AsyncSession, strategy_ids: list[int] | None, day: date, account_id: int | None
) -> ScalarResult[StrategyPnl]:
    stmt = select(StrategyPnl).where(StrategyPnl.day == day)
    if strategy_ids is not None:
        stmt = stmt.where(StrategyPnl.strategy_id.in_(strategy_ids))
    if account_id is not None:
        stmt = stmt.where(StrategyPnl.account_id == account_id)
    return await db.scalars(
        stmt.order_by(StrategyPnl.strategy_id, StrategyPnl.account_id, StrategyPnl.minute)
    )


async def upsert_pnl_points(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    statement = insert(StrategyPnl).values(rows)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["strategy_id", "account_id", "currency", "minute"],
            set_={
                name: statement.excluded[name]
                for name in ("booked", "open", "total", "held", "open_legs", "day", "day_booked", "day_open")
            },
        )
    )
