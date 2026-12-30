from __future__ import annotations

import asyncio
import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import HTTPException, Query, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.shared.base import IST, failure
from core.catalog import delta_products
from core.catalog.instruments import INSTRUMENT_COLUMNS, BrokerSymbol, Instrument, current_dir
from core.messaging.messaging import ORDER_CANCEL, ORDER_INTENT, ORDER_MODIFY
from core.trading.orders import OrderInvalid, OrderRequest, Status, plan, unit_name

from ...config.settings import settings
from ...database import orders as queries
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import Order, OrderEvent
from ...nats.orders_publish import Unreceived, _publish
from ...schemas.envelope import Envelope, http_kind, ok
from ...schemas.orders import (
    ChildOut,
    EventOut,
    OrderCreate,
    OrderDetail,
    OrderModify,
    OrderOut,
    TradeOut,
)
from ..accounts.accounts_sessions import get_account, require_session
from ..instruments import delta, query

UNCONFIRMED = "unconfirmed"
UNRECEIVED = "engine_unconfirmed"
UNRECEIVED_ORDER = (
    "Couldn't confirm that the engine received this order. "
    "It is marked rejected if the engine hasn't taken it within 2 minutes."
)


def today_ist() -> date:
    return utcnow().astimezone(IST).date()


async def _event(db: AsyncSession, **values: Any) -> None:
    await queries.insert_event(db, values)


async def _labels(db: AsyncSession) -> dict[int, str]:
    return {a.id: a.label for a in await queries.accounts(db)}


async def _counts(db: AsyncSession, intent_ids: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if intent_ids:
        for intent_id in await queries.child_intent_ids(db, intent_ids):
            counts[intent_id] = counts.get(intent_id, 0) + 1
    return counts


def order_out(row: Order, label: str | None, children: int) -> OrderOut:
    values = {name: getattr(row, name) for name in OrderOut.model_fields if hasattr(row, name)}
    values["unconfirmed"] = (row.error or {}).get("kind") == UNCONFIRMED
    return OrderOut(**values, account_label=label, children_count=children)


async def _out(db: AsyncSession, row: Order) -> OrderOut:
    labels = await _labels(db)
    counts = await _counts(db, [row.intent_id])
    return order_out(row, labels.get(row.account_id), counts.get(row.intent_id, 0))


def _instrument(key: str) -> Instrument | None:
    if delta_products.is_delta_key(key):
        products = delta.current()
        if products is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Delta Exchange's product list hasn't been downloaded yet. Use Update instruments on the Brokers page.",
            )
        return products.instrument(key)
    folder = current_dir(settings.data_dir)
    if folder is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Instrument lists haven't been downloaded yet. Use Update instruments on the Brokers page.",
        )
    row = query.get(folder, key)
    if row is None:
        return None
    brokers = {b: BrokerSymbol(**v) for b, v in row["brokers"].items() if v}
    return Instrument(**{c: row[c] for c in INSTRUMENT_COLUMNS}, brokers=brokers)


def _invalid(exc: OrderInvalid):
    if exc.field:
        return FieldErrors({exc.field: exc.message})
    return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.message)


async def _order(db: AsyncSession, intent_id: str) -> Order:
    row = await queries.order_by_intent(db, intent_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This order doesn't exist.")
    return row


def quantity_doubt(quantity: int, unit: str, lot_size: int | None) -> str | None:
    lot = int(lot_size or 1)
    if unit != "lots" or lot <= 1 or quantity <= 0 or quantity % lot:
        return None
    return (
        f"{quantity:,} lots is {quantity * lot:,} units (lot size {lot}). Quantity is in lots: send 1 for one "
        f"lot ({lot} units); if you meant {quantity:,} units, send {quantity // lot:,}. To place {quantity:,} "
        "lots, send confirm_quantity: true."
    )


async def place_order(body: OrderCreate, request: Request, db: Db) -> Envelope[OrderOut]:
    account = await get_account(db, body.account_id)
    require_session(request, account)
    intent_id = body.intent_id or f"m{uuid.uuid4().hex[:24]}"
    existing = await queries.order_by_intent(db, intent_id)
    if existing is not None:
        return ok(await _out(db, existing))
    await db.commit()
    data = {
        **body.model_dump(exclude={"confirm_quantity"}),
        "intent_id": intent_id,
        "source": "manual",
        "created_at": utcnow().isoformat(),
    }
    try:
        order = OrderRequest.from_dict(data)
        instrument = await asyncio.to_thread(_instrument, order.instrument)
        checked = plan(order, instrument, account.broker, today=today_ist())
    except OrderInvalid as exc:
        raise _invalid(exc) from None
    doubt = quantity_doubt(order.quantity, unit_name(checked.instrument.segment), checked.instrument.lot_size)
    if doubt is not None and not body.confirm_quantity:
        raise FieldErrors({"quantity": doubt})
    now = utcnow()
    row = Order(
        intent_id=intent_id,
        strategy_id=order.strategy_id,
        source="manual",
        account_id=account.id,
        broker=account.broker,
        instrument=order.instrument,
        instrument_name=checked.instrument.display_name,
        broker_symbol=checked.broker_symbol,
        broker_token=checked.broker_token,
        broker_exchange=checked.broker_exchange,
        segment=checked.instrument.segment,
        expiry=checked.instrument.expiry,
        lot_size=checked.instrument.lot_size,
        quantity_unit=unit_name(checked.instrument.segment),
        multiplier=checked.multiplier,
        side=order.side,
        quantity=order.quantity,
        order_type=order.order_type,
        product=order.product,
        validity=order.validity,
        price=None if order.price is None else str(order.price),
        trigger_price=None if order.trigger_price is None else str(order.trigger_price),
        after_market=order.after_market,
        max_child_qty=order.max_child_qty,
        max_child=checked.max_child,
        children_planned=len(checked.children),
        status=Status.PENDING,
        final=False,
        filled_qty=0,
        pending_qty=order.quantity,
        reason="Sent to the engine.",
        trade_date=now.astimezone(IST).date(),
        created_at=now,
        updated_at=now,
        version=0,
    )
    queries.add_order(db, row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return ok(await _out(db, await _order(db, intent_id)))
    try:
        await _publish(request, ORDER_INTENT.format(account_id=account.id), order.to_dict(), intent_id)
    except HTTPException as exc:
        row = await _order(db, intent_id)
        if row.version == 0:
            row.status, row.final, row.reason, row.pending_qty = Status.REJECTED, True, exc.detail, 0
            row.error = failure(http_kind(exc.status_code))
        await db.commit()
        raise
    except Unreceived:
        await queries.mark_unreceived(db, intent_id, reason=UNRECEIVED_ORDER, error=failure(UNRECEIVED))
        await db.commit()
        row = await _order(db, intent_id)
        await db.refresh(row)
        return ok(await _out(db, row), message=UNRECEIVED_ORDER)
    return ok(await _out(db, await _order(db, intent_id)))


async def list_orders(
    db: Db,
    account_id: int | None = None,
    strategy_id: str | None = None,
    status_: Annotated[str | None, Query(alias="status")] = None,
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> Envelope[list[OrderOut]]:
    rows = list(
        await queries.orders_of_day(db, day or today_ist(), account_id, strategy_id, status_, limit, offset)
    )
    labels = await _labels(db)
    counts = await _counts(db, [r.intent_id for r in rows])
    return ok([order_out(r, labels.get(r.account_id), counts.get(r.intent_id, 0)) for r in rows])


async def read_order(intent_id: str, db: Db) -> Envelope[OrderDetail]:
    row = await _order(db, intent_id)
    children = await queries.children_of(db, intent_id)
    events = await queries.events_of(db, intent_id)
    trades: dict[str, list[TradeOut]] = {}
    for trade in await queries.trades_of(db, intent_id):
        trades.setdefault(trade.client_id, []).append(TradeOut.model_validate(trade, from_attributes=True))
    children = [
        ChildOut.model_validate(c, from_attributes=True).model_copy(
            update={"trades": trades.get(c.client_id, [])}
        )
        for c in children
    ]
    base = await _out(db, row)
    return ok(
        OrderDetail(
            **base.model_dump(),
            children=children,
            events=[EventOut.model_validate(e, from_attributes=True) for e in events],
        )
    )


async def order_not_placed(intent_id: str, request: Request, db: Db) -> Envelope[OrderOut]:
    row = await _order(db, intent_id)
    if row.final:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This order is already {row.status.lower()}.")
    if (row.error or {}).get("kind") != UNCONFIRMED:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The broker has confirmed this order, so it can't be marked as not at the broker. Cancel it instead.",
        )
    ref = f"notplaced:{uuid.uuid4().hex}"
    await _event(
        db,
        intent_id=intent_id,
        client_id=None,
        kind="note",
        status=None,
        broker_status=None,
        filled_qty=None,
        average_price=None,
        message="Marked by hand as not at the broker.",
        ref=ref,
        at=utcnow(),
    )
    await db.commit()
    subject = ORDER_CANCEL.format(account_id=row.account_id)
    try:
        await _publish(request, subject, {"intent_id": intent_id, "not_placed": True}, ref)
    except Unreceived:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Couldn't confirm that the engine received this. Check the order and try again if it's still open.",
        ) from None
    return ok(await _out(db, await _order(db, intent_id)))


async def cancel_order(intent_id: str, request: Request, db: Db) -> Envelope[OrderOut]:
    row = await _order(db, intent_id)
    if row.final:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This order is already {row.status.lower()}.")
    account_id = row.account_id
    ref = f"cancelreq:{uuid.uuid4().hex}"
    await _event(
        db,
        intent_id=intent_id,
        client_id=None,
        kind="note",
        status=None,
        broker_status=None,
        filled_qty=None,
        average_price=None,
        message="Cancel requested.",
        ref=ref,
        at=utcnow(),
    )
    await db.commit()
    try:
        await _publish(request, ORDER_CANCEL.format(account_id=account_id), {"intent_id": intent_id}, ref)
    except Unreceived:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Couldn't confirm that the engine received the cancel request. "
            "Check the order and cancel it again if it's still open.",
        ) from None
    return ok(await _out(db, await _order(db, intent_id)))


async def modify_order(intent_id: str, body: OrderModify, request: Request, db: Db) -> Envelope[OrderOut]:
    if "quantity" in body.model_fields_set and body.quantity not in (None, ""):
        raise FieldErrors({"quantity": "Quantity can't be modified; cancel and place a new order."})
    row = await _order(db, intent_id)
    if row.final:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This order is already {row.status.lower()}.")
    changes = {
        k: getattr(body, k) for k in ("order_type", "price", "trigger_price") if k in body.model_fields_set
    }
    if not changes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Change the price, trigger price or order type."
        )
    current = {
        "intent_id": row.intent_id,
        "account_id": row.account_id,
        "instrument": row.instrument,
        "side": row.side,
        "quantity": row.quantity,
        "order_type": row.order_type,
        "product": row.product,
        "validity": row.validity,
        "price": row.price,
        "trigger_price": row.trigger_price,
        "after_market": row.after_market,
    }
    broker = row.broker or ""
    account_id = row.account_id
    await db.commit()
    merged = {**current, **changes}
    if (
        merged["order_type"]
        and str(merged["order_type"]).upper() in ("SL_M", "MARKET")
        and "price" not in changes
    ):
        merged["price"] = None
    if (
        merged["order_type"]
        and str(merged["order_type"]).upper() in ("LIMIT", "MARKET")
        and "trigger_price" not in changes
    ):
        merged["trigger_price"] = None
    try:
        order = OrderRequest.from_dict(merged)
        if order.order_type not in ("LIMIT", "SL", "SL_M"):
            raise OrderInvalid("Orders can be changed between LIMIT, SL and SL-M only.", "order_type")
        instrument = await asyncio.to_thread(_instrument, order.instrument)
        plan(order, instrument, broker, today=today_ist())
    except OrderInvalid as exc:
        raise _invalid(exc) from None
    modify_id = (body.modify_id or f"x{uuid.uuid4().hex[:20]}").strip()[:64]
    described = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in changes.items())
    try:
        queries.add_event(
            db,
            OrderEvent(
                intent_id=intent_id,
                client_id=None,
                kind="modify",
                status="REQUESTED",
                message=f"Modify {modify_id} requested: {described}.",
                ref=f"modreq:{modify_id}",
                at=utcnow(),
            ),
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return ok(await _out(db, await _order(db, intent_id)))
    payload = {"intent_id": intent_id, "modify_id": modify_id}
    for key, value in changes.items():
        payload[key] = None if value in (None, "") else str(value)
    try:
        await _publish(request, ORDER_MODIFY.format(account_id=account_id), payload, f"mod:{modify_id}")
    except Unreceived:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Couldn't confirm that the engine received the change. Check the order before trying again.",
        ) from None
    return ok(await _out(db, await _order(db, intent_id)))
