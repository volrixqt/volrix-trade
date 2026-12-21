from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from core.trading.orders import Status, is_final

from ..network.http import Pool
from ..network.route import Route
from ..shared.base import (
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    RouteError,
    Session,
    SessionExpired,
    UnreadableAnswer,
    safe_message,
)
from ..shared.capabilities import QUOTES
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    OrderSpec,
    Placement,
    StatusMap,
    needs_quote,
    ours,
    protected_limit,
    quantities,
    reverse,
    side_of,
    text,
    to_amount,
    to_int,
    to_price,
)
from . import api

PRODUCT = {"DELIVERY": "CNC", "INTRADAY": "MIS", "CARRYFORWARD": "NRML"}
NO_REASON = {"", "none"}
OUR_PRODUCT = reverse(PRODUCT)
OUR_ORDER_TYPE = reverse({"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "SL", "SL_M": "SL-M"})
SEGMENTS = {"NSE": "NSE_EQ", "BSE": "BSE_EQ", "NFO": "NSE_FO", "BFO": "BSE_FO", "MCX": "MCX_FO"}
POSITIONS_TYPE = "historical"

STATUS = StatusMap(
    "pocketful",
    {
        "PENDING": Status.PENDING,
        "CONFIRMED": Status.PENDING,
        "MODCONFIRMED": Status.PENDING,
        "MODIFY_CONFIRMED": Status.PENDING,
        "AMO_REQ_RECEIVED": Status.PENDING,
        "AMO_MODIFY_CONFIRMED": Status.PENDING,
        "ACCEPTED": Status.PENDING,
        "EXCHANGE_RESPONSE_PENDING": Status.PENDING,
        "OPEN": Status.PENDING,
        "NEW": Status.PENDING,
        "PUT_ORDER_REQ_RECEIVED": Status.PENDING,
        "VALIDATION_PENDING": Status.PENDING,
        "OPEN_PENDING": Status.PENDING,
        "TRIGGER_PENDING": Status.PENDING,
        "PARTIALLY_FILLED": Status.PENDING,
        "MODIFIED": Status.PENDING,
        "MODIFY_PENDING": Status.PENDING,
        "MODIFY_VALIDATION_PENDING": Status.PENDING,
        "MODIFY_REJECTED": Status.PENDING,
        "CANCEL_PENDING": Status.PENDING,
        "CANCEL_REJECTED": Status.PENDING,
        "COMPLETE": Status.EXECUTED,
        "COMPLETED": Status.EXECUTED,
        "EXECUTED": Status.EXECUTED,
        "FILLED": Status.EXECUTED,
        "TRADED": Status.EXECUTED,
        "CANCELLED": Status.CANCELLED,
        "CANCELED": Status.CANCELLED,
        "AMO_CANCEL_CONFIRMED": Status.CANCELLED,
        "AMO_CANCELLED": Status.CANCELLED,
        "CANCEL_CONFIRMED": Status.CANCELLED,
        "EXPIRED": Status.CANCELLED,
        "REJECTED": Status.REJECTED,
        "AMO_REJECTED": Status.REJECTED,
    },
)


def book_tag(client_id: str) -> str:
    return str(api.order_number(client_id))


def execution_type(after_market: bool) -> str:
    return "AMO" if after_market else "REGULAR"


def request(spec: OrderSpec, client_code: str) -> dict[str, Any]:
    if spec.order_type not in ("LIMIT", "SL"):
        raise ValueError("Pocketful orders must be converted to LIMIT/SL first (prepare)")
    return {
        "exchange": spec.exchange,
        "instrument_token": str(spec.token),
        "client_id": client_code,
        "order_type": spec.order_type,
        "amo": spec.after_market,
        "price": float(spec.price) if spec.price is not None else 0,
        "quantity": spec.quantity,
        "disclosed_quantity": 0,
        "validity": spec.validity,
        "product": PRODUCT[spec.product],
        "order_side": spec.side,
        "device": api.DEVICE,
        "user_order_id": api.order_number(spec.client_id),
        "trigger_price": float(spec.trigger_price) if spec.trigger_price is not None else 0,
        "execution_type": execution_type(spec.after_market),
    }


def modify_request(spec: OrderSpec, client_code: str, broker_order_id: str) -> dict[str, Any]:
    data = request(spec, client_code)
    data.pop("amo")
    return {**data, "oms_order_id": broker_order_id}


def epoch(value: Any) -> datetime | None:
    seconds = to_int(value)
    return datetime.fromtimestamp(seconds, UTC) if seconds > 0 else None


def reason(row: dict[str, Any]) -> str | None:
    for field in ("rejection_reason", "order_status_info"):
        message = safe_message(row.get(field))
        if message and message.lower() not in NO_REASON:
            return message
    return None


def order_id(value: Any) -> str | None:
    out = text(value)
    return None if out in (None, "0") else out


def raw_status(row: dict[str, Any]) -> str | None:
    return text(row.get("order_status"))


def normalise(row: dict[str, Any]) -> BrokerOrder:
    quantity = to_int(row.get("quantity"))
    filled = to_int(row.get("filled_quantity"))
    raw = raw_status(row)
    status = STATUS(raw, row.get(api.BOOK_KEY), quantity > 0 and filled >= quantity)
    remaining = row.get("remaining_quantity")
    pending, cancelled = quantities(
        status, quantity, filled, None if remaining in (None, "") else to_int(remaining)
    )
    average = to_price(row.get("average_trade_price")) or to_price(row.get("average_price"))
    return BrokerOrder(
        broker_order_id=str(row.get("oms_order_id")),
        client_id=order_id(row.get("user_order_id")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=average if filled else None,
        exchange_order_id=order_id(row.get("exchange_order_id")),
        placed_at=epoch(row.get("order_entry_time")),
        exchange_at=epoch(row.get("exchange_time")),
        message=reason(row),
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("trigger_price")),
        instrument=ref(row),
        side=side_of(row.get("order_side")),
        product=ours(OUR_PRODUCT, row.get("product")),
        order_type=ours(OUR_ORDER_TYPE, row.get("order_type")),
        validity=text(row.get("validity")),
        after_market=after_market(row),
    )


def after_market(row: dict[str, Any]) -> bool | None:
    kind = text(row.get("execution_type"))
    return kind.upper() == "AMO" if kind else None


def ref(row: dict[str, Any]) -> BrokerRef:
    exchange = text(row.get("exchange"))
    token = text(row.get("instrument_token"))
    segment = SEGMENTS.get(exchange or "")
    return BrokerRef(
        exchange=exchange,
        token=token,
        symbol=text(row.get("trading_symbol")),
        key=f"{segment}:{token}" if segment and token else None,
    )


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    net = to_int(row.get("net_quantity"))
    buy_avg = to_amount(row.get("average_buy_price"))
    sell_avg = to_amount(row.get("average_sell_price"))
    net_avg = to_price(row.get("average_price"))
    if net_avg is None and net:
        net_avg = buy_avg if net > 0 else sell_avg
    last = to_amount(row.get("ltp"))
    net_amount = to_amount(row.get("net_amount"))
    multiplier = to_amount(row.get("multiplier")) or Decimal(1)
    if net_amount is None or (net and not last):
        pnl = None
    else:
        pnl = net_amount + net * (last or 0) * multiplier
    carried = [row.get(field) for field in ("cf_buy_quantity", "cf_sell_quantity")]
    return BrokerPosition(
        instrument=ref(row),
        product=ours(OUR_PRODUCT, row.get("product")),
        net_qty=net,
        buy_qty=to_int(row.get("buy_quantity")),
        sell_qty=to_int(row.get("sell_quantity")),
        buy_avg=buy_avg,
        sell_avg=sell_avg,
        net_avg=net_avg,
        last_price=last,
        pnl=pnl,
        overnight_qty=to_int(carried[0]) - to_int(carried[1]) if any(map(text, carried)) else None,
    )


def latest(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    final = [row for row in rows if is_final(STATUS(text(row.get("status"))))]
    pool = final or rows
    if not pool:
        return None
    row = max(pool, key=lambda r: (to_int(r.get("fill_quantity")), to_int(r.get("last_modified"))))
    most = max(rows, key=lambda r: (to_int(r.get("fill_quantity")), to_int(r.get("last_modified"))))
    if to_int(most.get("fill_quantity")) > to_int(row.get("fill_quantity")):
        row = {**row, "fill_quantity": most.get("fill_quantity"), "avg_price": most.get("avg_price")}
    return row


def normalise_history(order_id: str, row: dict[str, Any]) -> BrokerOrder:
    return normalise(
        {
            "oms_order_id": order_id,
            "user_order_id": row.get("user_order_id") or row.get("client_order_id"),
            "order_status": row.get("status"),
            "quantity": row.get("quantity"),
            "filled_quantity": row.get("fill_quantity"),
            "remaining_quantity": row.get("remaining_quantity"),
            "average_trade_price": row.get("avg_price"),
            "exchange_order_id": row.get("exchange_order_id"),
            "rejection_reason": row.get("reject_reason"),
            "price": row.get("price"),
            "trigger_price": row.get("trigger_price"),
            "exchange": row.get("exchange"),
            "instrument_token": row.get("instrument_token") or row.get("token"),
            "trading_symbol": row.get("trading_symbol") or row.get("symbol"),
            "order_side": row.get("order_side"),
            "product": row.get("product"),
            "order_type": row.get("order_type"),
            "validity": row.get("validity"),
        }
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    filled = row.get("filled_quantity")
    quantity = to_int(filled) if filled not in (None, "") else to_int(row.get("quantity"))
    price = (
        to_price(row.get("trade_price"))
        or to_price(row.get("average_trade_price"))
        or to_price(row.get("price"))
        or Decimal(0)
    )
    at = epoch(row.get("exchange_time"))
    trade_id = text(row.get("trade_id")) or ":".join(
        str(part) for part in (row.get("oms_order_id"), to_int(row.get("exchange_time")), quantity, price)
    )
    return BrokerTrade(
        trade_id=trade_id,
        broker_order_id=order_id(row.get("oms_order_id")),
        exchange_order_id=order_id(row.get("exchange_order_id")),
        quantity=quantity,
        price=price,
        at=at,
    )


class PocketfulOrders:
    broker = "pocketful"
    by_id_max = 2

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._pool = Pool(transport, route, timeout=api.TIMEOUT)

    def _client(self):
        return self._pool()

    async def aclose(self) -> None:
        await self._pool.aclose()

    def book_tag(self, client_id: str) -> str:
        return book_tag(client_id)

    def prepare_category(self, spec: OrderSpec) -> str | None:
        return QUOTES if needs_quote(spec) else None

    async def last_price(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Decimal:
        async with self._client() as client:
            price = await api.last_price(client, session, spec.exchange, str(spec.token))
        if price is None:
            raise BrokerError(
                "Pocketful has no last price for this instrument, so a market order can't be priced."
            )
        return price

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return await protected_limit(spec, lambda: self.last_price(credentials, session, spec))

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                body, answer = await api.fetch(
                    client, "POST", "/api/v1/orders", session, json=request(spec, credentials["client_id"])
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        broker_order_id = order_id(api.data_of(body).get("oms_order_id"))
        if not broker_order_id:
            raise UnreadableAnswer(
                "Pocketful accepted the order but returned no order ID.", reply=answer.reply
            )
        return Placement(broker_order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            rows = await api.order_rows(client, credentials, session)
        return [normalise(row) for row in rows]

    async def orders_by_id(
        self, credentials: dict[str, str], session: Session, order_ids: list[str]
    ) -> list[BrokerOrder]:
        out: list[BrokerOrder] = []
        async with self._client() as client:
            for order_id in order_ids:
                try:
                    rows = await api.order_history(client, credentials, session, order_id)
                except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                    raise
                except BrokerError:
                    continue
                row = latest(rows)
                if row is not None:
                    out.append(normalise_history(order_id, row))
        return out

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            body = await api.call(
                client, "GET", "/api/v1/trades", session, params={"client_id": credentials["client_id"]}
            )
        return [normalise_trade(row) for row in api.rows_of(body) if text(row.get("oms_order_id"))]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            body = await api.call(
                client,
                "GET",
                "/api/v1/positions",
                session,
                params={"client_id": credentials["client_id"], "type": POSITIONS_TYPE},
            )
        rows = body.get("data")
        return (
            [normalise_position(row) for row in rows if isinstance(row, dict)]
            if isinstance(rows, list)
            else []
        )

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        async with self._client() as client:
            await api.call(
                client,
                "PUT",
                "/api/v1/orders",
                session,
                json=modify_request(spec, credentials["client_id"], broker_order_id),
            )

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        async with self._client() as client:
            await api.cancel(client, credentials, session, broker_order_id, execution_type(spec.after_market))
