from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from brokers.shared.base import IST, failure
from core.trading.orders import Status

from ...database import orders as queries
from ...database.session import utcnow
from ...models import ChildOrder, Order
from ...schemas.envelope import broker_said
from ..accounts.redaction import account_secrets, scrub_any
from ..strategies.pnl import USD_SEGMENTS
from ..updates import post_update
from .orders import UNCONFIRMED, UNRECEIVED, _event

UNRECEIVED_AFTER = timedelta(minutes=2)
NEVER_RECEIVED = "The engine never received this order. Nothing was sent to the broker."
NOT_TAKEN = (
    "Not sent: the order engine wasn't running when this order was placed. If it stopped just after you placed "
    "the order, check the broker first. Place it again if you still want it."
)


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class MissingParent(Exception):
    pass


PARENT_FIELDS = (
    "strategy_id",
    "source",
    "broker",
    "instrument",
    "instrument_name",
    "broker_symbol",
    "broker_token",
    "broker_exchange",
    "segment",
    "lot_size",
    "quantity_unit",
    "multiplier",
    "side",
    "quantity",
    "order_type",
    "product",
    "validity",
    "price",
    "trigger_price",
    "reference_price",
    "sent_order_type",
    "sent_price",
    "protection",
    "after_market",
    "max_child_qty",
    "leverage",
    "max_child",
    "children_planned",
    "status",
    "final",
    "filled_qty",
    "pending_qty",
    "average_price",
    "broker_status",
    "reason",
    "error",
    "version",
)
CHILD_FIELDS = (
    "seq",
    "quantity",
    "broker_quantity",
    "order_type",
    "price",
    "trigger_price",
    "protection",
    "status",
    "filled_qty",
    "pending_qty",
    "cancelled_qty",
    "average_price",
    "broker_order_id",
    "exchange_order_id",
    "broker_status",
    "reason",
    "error",
    "modifications",
    "version",
)


async def _without_secrets(db: AsyncSession, data: dict[str, Any]) -> dict[str, Any]:
    if not data.get("reason") and not data.get("error"):
        return data
    hidden = await account_secrets(db, int(data["account_id"]))
    return {**data, "reason": scrub_any(data.get("reason"), hidden), "error": scrub_any(data.get("error"), hidden)}


async def store_event(db: AsyncSession, payload: dict[str, Any]) -> None:
    kind = payload.get("type")
    if kind == "parent":
        data = await _without_secrets(db, payload["parent"])
        row = await queries.order_by_intent(db, data["intent_id"])
        if row is not None and int(data["version"]) <= row.version:
            return
        before = (row.status, row.final, row.filled_qty) if row else None
        created = _dt(data.get("created_at")) or utcnow()
        if row is None:
            row = Order(
                intent_id=data["intent_id"],
                account_id=int(data["account_id"]),
                trade_date=created.astimezone(IST).date(),
                created_at=created,
            )
            queries.add_order(db, row)
        for name in PARENT_FIELDS:
            if name in data:
                setattr(row, name, data[name])
        held = row.error if isinstance(row.error, dict) else {}
        if data.get("unconfirmed"):
            if held.get("kind") != UNCONFIRMED:
                row.error = {"kind": UNCONFIRMED, "broker": held.get("broker")}
        elif held.get("kind") in (UNCONFIRMED, UNRECEIVED):
            row.error = None
        row.expiry = date.fromisoformat(data["expiry"]) if data.get("expiry") else None
        row.multiplier = row.multiplier or 1
        row.children_planned = row.children_planned or 0
        row.updated_at = _dt(data.get("updated_at")) or utcnow()
        await db.flush()
        if before != (row.status, row.final, row.filled_qty):
            await _event(
                db,
                intent_id=row.intent_id,
                client_id=None,
                kind="status",
                status=row.status,
                broker_status=row.broker_status,
                filled_qty=row.filled_qty,
                average_price=row.average_price,
                message=row.reason,
                ref=f"p:{row.intent_id}:{row.version}",
                at=row.updated_at,
            )
        if row.final and (before is None or before[0] != row.status or not before[1]):
            await order_update(db, row)
    elif kind == "child":
        data = await _without_secrets(db, payload["child"])
        parent = await queries.order_by_intent(db, data["intent_id"])
        if parent is None:
            raise MissingParent(data["intent_id"])
        row = await queries.child_by_client(db, data["client_id"])
        if row is not None and int(data["version"]) <= row.version:
            return
        before = (row.status, row.broker_status, row.filled_qty) if row else None
        if row is None:
            row = ChildOrder(
                client_id=data["client_id"], intent_id=data["intent_id"], account_id=int(data["account_id"])
            )
            queries.add_child(db, row)
        for name in CHILD_FIELDS:
            if name in data:
                setattr(row, name, data[name])
        row.modifications = row.modifications or 0
        row.placed_at = _dt(data.get("placed_at"))
        row.exchange_at = _dt(data.get("exchange_at"))
        row.updated_at = _dt(data.get("updated_at")) or utcnow()
        await db.flush()
        if before != (row.status, row.broker_status, row.filled_qty):
            await _event(
                db,
                intent_id=row.intent_id,
                client_id=row.client_id,
                kind="status",
                status=row.status,
                broker_status=row.broker_status,
                filled_qty=row.filled_qty,
                average_price=row.average_price,
                message=row.reason,
                ref=f"c:{row.client_id}:{row.version}",
                at=row.updated_at,
            )
    elif kind == "trade":
        data = payload["trade"]
        parent = await queries.order_by_intent(db, data["intent_id"])
        if parent is None:
            raise MissingParent(data["intent_id"])
        at = _dt(data.get("at")) or utcnow()
        await queries.insert_trade(
            db,
            intent_id=parent.intent_id,
            client_id=data["client_id"],
            account_id=int(data["account_id"]),
            strategy_id=parent.strategy_id,
            instrument=parent.instrument,
            side=parent.side,
            trade_id=str(data["trade_id"])[:64],
            broker_order_id=data.get("broker_order_id"),
            exchange_order_id=data.get("exchange_order_id"),
            quantity=int(data["quantity"]),
            broker_quantity=int(data.get("broker_quantity") or data["quantity"]),
            price=str(data["price"]),
            trade_date=at.astimezone(IST).date(),
            at=at,
        )
    elif kind == "note":
        parent = await queries.order_by_intent(db, payload["intent_id"])
        if parent is None:
            raise MissingParent(payload["intent_id"])
        note = payload.get("message")
        if note:
            note = scrub_any(note, await account_secrets(db, parent.account_id))
        await _event(
            db,
            intent_id=payload["intent_id"],
            client_id=payload.get("client_id"),
            kind=str(payload.get("kind") or "note")[:16],
            status=payload.get("status"),
            broker_status=None,
            filled_qty=None,
            average_price=None,
            message=note,
            ref=str(payload.get("ref") or uuid.uuid4().hex)[:120],
            at=_dt(payload.get("at")) or utcnow(),
        )


FINAL_UPDATES = {
    Status.EXECUTED: ("info", "executed"),
    Status.CANCELLED: ("info", "cancelled"),
    Status.REJECTED: ("error", "rejected"),
}


def _quantity(row: Order, quantity: int) -> str:
    unit = row.quantity_unit or "shares"
    if quantity == 1:
        unit = unit.rstrip("s")
    return f"{quantity} {unit}"


def _sign(row: Order) -> str:
    return "$" if row.segment in USD_SEGMENTS else "₹"


async def order_update(db: AsyncSession, row: Order) -> None:
    status_ = Status(row.status) if row.status in Status.__members__ else None
    if status_ not in FINAL_UPDATES:
        return
    level, word = FINAL_UPDATES[status_]
    account = await queries.account_by_id(db, row.account_id)
    label = account.label if account else f"Account {row.account_id}"
    name = row.instrument_name or row.broker_symbol or row.instrument
    title = f"{label}: {row.side} {_quantity(row, row.quantity)} {name} {word}"
    if status_ == Status.EXECUTED:
        price = f" at an average of {_sign(row)}{row.average_price}" if row.average_price else ""
        message = f"Filled {_quantity(row, row.filled_qty)}{price}."
    elif status_ == Status.REJECTED:
        message = row.reason or "The broker rejected the order."
        said = broker_said(row.error, message)
        if said:
            message = f"{message} {said}"
    else:
        message = row.reason or "The order was cancelled."
        if row.filled_qty:
            price = f" at {_sign(row)}{row.average_price}" if row.average_price else ""
            message = f"{message} {_quantity(row, row.filled_qty)} filled{price} before that."
    await post_update(
        db,
        level=level,
        category="orders",
        title=title,
        message=message,
        account_id=row.account_id,
        intent_id=row.intent_id,
        dedupe_key=f"order:{row.intent_id}:{row.status}",
        cooldown=7 * 24 * 3600,
        at=row.updated_at,
    )


async def has_unreceived(db: AsyncSession, now: datetime) -> bool:
    rows = await queries.unreceived_candidates(db, now - UNRECEIVED_AFTER)
    return rows.first() is not None


async def settle_unreceived(db: AsyncSession, now: datetime, intent_ids: list[str] | None = None) -> int:
    rows = await queries.unreceived_candidates(db, now if intent_ids is not None else now - UNRECEIVED_AFTER)
    settled = 0
    for row in rows.all():
        if intent_ids is not None and row.intent_id not in intent_ids:
            continue
        unreceived = (row.error or {}).get("kind") == UNRECEIVED
        done = await queries.reject_unreceived(
            db,
            row.id,
            status=Status.REJECTED,
            reason=NEVER_RECEIVED if unreceived else NOT_TAKEN,
            error=failure("unavailable"),
            updated_at=now,
        )
        if not done.rowcount:
            continue
        await db.refresh(row)
        await _event(
            db,
            intent_id=row.intent_id,
            client_id=None,
            kind="status",
            status=row.status,
            broker_status=None,
            filled_qty=0,
            average_price=None,
            message=row.reason,
            ref=f"p:{row.intent_id}:unreceived",
            at=now,
        )
        await order_update(db, row)
        settled += 1
    return settled
