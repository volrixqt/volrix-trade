from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import Result, ScalarResult, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, ChildOrder, Order, OrderEvent, StaticIp, Trade


async def insert_event(db: AsyncSession, values: dict[str, Any]) -> None:
    await db.execute(insert(OrderEvent).values(**values).on_conflict_do_nothing(index_elements=["ref"]))


def add_event(db: AsyncSession, row: OrderEvent) -> None:
    db.add(row)


async def order_by_intent(db: AsyncSession, intent_id: str) -> Order | None:
    return await db.scalar(select(Order).where(Order.intent_id == intent_id))


async def order_id_by_intent(db: AsyncSession, intent_id: str) -> int | None:
    return await db.scalar(select(Order.id).where(Order.intent_id == intent_id))


def add_order(db: AsyncSession, row: Order) -> None:
    db.add(row)


async def child_by_client(db: AsyncSession, client_id: str) -> ChildOrder | None:
    return await db.scalar(select(ChildOrder).where(ChildOrder.client_id == client_id))


def add_child(db: AsyncSession, row: ChildOrder) -> None:
    db.add(row)


async def insert_trade(
    db: AsyncSession,
    *,
    intent_id: str,
    client_id: str,
    account_id: int,
    strategy_id: str | None,
    instrument: str,
    side: str,
    trade_id: str,
    broker_order_id: str | None,
    exchange_order_id: str | None,
    quantity: int,
    broker_quantity: int,
    price: str,
    trade_date: date,
    at: datetime,
) -> None:
    await db.execute(
        insert(Trade)
        .values(
            intent_id=intent_id,
            client_id=client_id,
            account_id=account_id,
            strategy_id=strategy_id,
            instrument=instrument,
            side=side,
            trade_id=trade_id,
            broker_order_id=broker_order_id,
            exchange_order_id=exchange_order_id,
            quantity=quantity,
            broker_quantity=broker_quantity,
            price=price,
            trade_date=trade_date,
            at=at,
        )
        .on_conflict_do_nothing(index_elements=["client_id", "trade_id"])
    )


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def static_ip_by_id(db: AsyncSession, static_ip_id: int) -> StaticIp | None:
    return await db.get(StaticIp, static_ip_id)


async def accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount))


async def open_parents(db: AsyncSession) -> ScalarResult[Order]:
    return await db.scalars(select(Order).where(Order.final.is_(False)))


async def children_of_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[ChildOrder]:
    return await db.scalars(select(ChildOrder).where(ChildOrder.intent_id.in_(intent_ids)))


async def child_intent_ids(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[str]:
    return await db.scalars(select(ChildOrder.intent_id).where(ChildOrder.intent_id.in_(intent_ids)))


async def intent_ids_since(db: AsyncSession, since: date) -> ScalarResult[str]:
    return await db.scalars(select(Order.intent_id).where(Order.trade_date >= since))


async def modify_refs_since(db: AsyncSession, since: datetime) -> ScalarResult[str]:
    return await db.scalars(
        select(OrderEvent.ref).where(OrderEvent.ref.like("modreq:%"), OrderEvent.at >= since)
    )


async def modify_refs_of_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[str]:
    return await db.scalars(
        select(OrderEvent.ref).where(
            OrderEvent.kind == "modify",
            OrderEvent.client_id.is_(None),
            OrderEvent.intent_id.in_(intent_ids),
        )
    )


async def cancel_requested_intents(db: AsyncSession, intent_ids: list[str]) -> ScalarResult[str]:
    return await db.scalars(
        select(OrderEvent.intent_id).where(
            OrderEvent.ref.like("cancelreq:%"),
            OrderEvent.intent_id.in_(intent_ids),
        )
    )


async def unreceived_candidates(db: AsyncSession, before: datetime) -> ScalarResult[Order]:
    return await db.scalars(
        select(Order).where(Order.final.is_(False), Order.version == 0, Order.created_at <= before)
    )


async def reject_unreceived(
    db: AsyncSession, order_id: int, *, status: str, reason: str, error: dict[str, Any], updated_at: datetime
) -> Result[Any]:
    return await db.execute(
        update(Order)
        .where(Order.id == order_id, Order.version == 0, Order.final.is_(False))
        .values(
            status=status,
            final=True,
            pending_qty=0,
            reason=reason,
            error=error,
            updated_at=updated_at,
        )
    )


async def mark_unreceived(db: AsyncSession, intent_id: str, *, reason: str, error: dict[str, Any]) -> None:
    await db.execute(
        update(Order)
        .where(Order.intent_id == intent_id, Order.version == 0)
        .values(reason=reason, error=error)
    )


async def orders_of_day(
    db: AsyncSession,
    day: date,
    account_id: int | None,
    strategy_id: str | None,
    status_: str | None,
    limit: int,
    offset: int = 0,
) -> ScalarResult[Order]:
    stmt = select(Order).where(Order.trade_date == day)
    if account_id is not None:
        stmt = stmt.where(Order.account_id == account_id)
    if strategy_id:
        stmt = stmt.where(Order.strategy_id == strategy_id)
    if status_:
        stmt = stmt.where(Order.status == status_.upper())
    stmt = stmt.order_by(Order.created_at.desc(), Order.id.desc())
    if offset > 0:
        stmt = stmt.offset(offset)
    return await db.scalars(stmt.limit(limit))


async def children_of(db: AsyncSession, intent_id: str) -> ScalarResult[ChildOrder]:
    return await db.scalars(
        select(ChildOrder).where(ChildOrder.intent_id == intent_id).order_by(ChildOrder.seq)
    )


async def events_of(db: AsyncSession, intent_id: str) -> ScalarResult[OrderEvent]:
    return await db.scalars(
        select(OrderEvent).where(OrderEvent.intent_id == intent_id).order_by(OrderEvent.at, OrderEvent.id)
    )


async def trades_of(db: AsyncSession, intent_id: str) -> ScalarResult[Trade]:
    return await db.scalars(select(Trade).where(Trade.intent_id == intent_id).order_by(Trade.at, Trade.id))
