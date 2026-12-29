from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from core.trading import protection
from core.trading.orders import Status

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
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    OrderSpec,
    Placement,
    StatusMap,
    ist_time,
    ours,
    protected_param,
    quantities,
    reverse,
    side_of,
    text,
    to_amount,
    to_int,
    to_price,
)
from .client import TIMEOUT, _access, _answer, _call

ORDER_TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "SL", "SL_M": "SL-M"}
PRODUCT = {"INTRADAY": "MIS", "DELIVERY": "CNC", "CARRYFORWARD": "NRML", "MTF": "MTF"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)

STATUS = StatusMap(
    "kite",
    {
        "PUT ORDER REQ RECEIVED": Status.PENDING,
        "VALIDATION PENDING": Status.PENDING,
        "OPEN PENDING": Status.PENDING,
        "MODIFY VALIDATION PENDING": Status.PENDING,
        "MODIFY PENDING": Status.PENDING,
        "TRIGGER PENDING": Status.PENDING,
        "CANCEL PENDING": Status.PENDING,
        "AMO REQ RECEIVED": Status.PENDING,
        "AFTER MARKET ORDER REQ RECEIVED": Status.PENDING,
        "MODIFY AFTER MARKET ORDER REQ RECEIVED": Status.PENDING,
        "MODIFY AMO REQ RECEIVED": Status.PENDING,
        "OPEN": Status.PENDING,
        "MODIFIED": Status.PENDING,
        "NOT MODIFIED": Status.PENDING,
        "NOT CANCELLED": Status.PENDING,
        "UPDATE": Status.PENDING,
        "COMPLETE": Status.EXECUTED,
        "CANCELLED": Status.CANCELLED,
        "CANCELLED AFTER MARKET ORDER": Status.CANCELLED,
        "CANCELLED AMO": Status.CANCELLED,
        "LAPSED": Status.CANCELLED,
        "REJECTED": Status.REJECTED,
    },
)
TIME_FORMATS = ("%Y-%m-%d %H:%M:%S",)


def variety(spec: OrderSpec) -> str:
    return "amo" if spec.after_market else "regular"


def request(spec: OrderSpec) -> dict[str, str]:
    data = {
        "tradingsymbol": spec.symbol,
        "exchange": spec.exchange,
        "transaction_type": spec.side,
        "order_type": ORDER_TYPE[spec.order_type],
        "quantity": str(spec.quantity),
        "product": PRODUCT[spec.product],
        "validity": spec.validity,
        "tag": spec.client_id,
    }
    if spec.order_type in ("LIMIT", "SL"):
        data["price"] = str(spec.price)
    if spec.order_type in ("SL", "SL_M"):
        data["trigger_price"] = str(spec.trigger_price)
    if spec.order_type in ("MARKET", "SL_M"):
        data["market_protection"] = protection_value(spec)
    return data


def protection_value(spec: OrderSpec) -> str:
    percent = spec.protection or protection.market_percent(spec.instrument_type)
    return protection.percent_text(percent) or "-1"


def map_status(raw: str) -> Status:
    return STATUS(raw)


def normalise(row: dict[str, Any]) -> BrokerOrder:
    filled = to_int(row.get("filled_quantity"))
    quantity = to_int(row.get("quantity"))
    raw = text(row.get("status"))
    status = map_status(raw or "")
    pending, cancelled = quantities(status, quantity, filled, to_int(row.get("pending_quantity")))
    if status == Status.CANCELLED and row.get("cancelled_quantity") is not None:
        cancelled = to_int(row.get("cancelled_quantity"))
    tag = text(row.get("tag"))
    if not tag and isinstance(row.get("tags"), list) and row["tags"]:
        tag = text(row["tags"][0])
    return BrokerOrder(
        broker_order_id=str(row.get("order_id")),
        client_id=tag,
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("average_price")) if filled else None,
        exchange_order_id=text(row.get("exchange_order_id")),
        placed_at=ist_time(row.get("order_timestamp"), TIME_FORMATS),
        exchange_at=ist_time(row.get("exchange_timestamp"), TIME_FORMATS),
        message=safe_message(row.get("status_message")),
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("trigger_price")),
        instrument=ref(row),
        side=side_of(row.get("transaction_type")),
        product=ours(OUR_PRODUCT, row.get("product")),
        order_type=ours(OUR_ORDER_TYPE, row.get("order_type")),
        validity=text(row.get("validity")),
        after_market=text(row.get("variety")) == "amo" if row.get("variety") else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    return BrokerRef(
        exchange=text(row.get("exchange")),
        token=text(row.get("instrument_token")),
        symbol=text(row.get("tradingsymbol")),
    )


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    return BrokerPosition(
        instrument=ref(row),
        product=ours(OUR_PRODUCT, row.get("product")),
        net_qty=to_int(row.get("quantity")),
        buy_qty=to_int(row.get("buy_quantity")),
        sell_qty=to_int(row.get("sell_quantity")),
        buy_avg=to_amount(row.get("buy_price")),
        sell_avg=to_amount(row.get("sell_price")),
        net_avg=to_amount(row.get("average_price")),
        last_price=to_amount(row.get("last_price")),
        realised_pnl=to_amount(row.get("realised")),
        unrealised_pnl=to_amount(row.get("unrealised")),
        pnl=to_amount(row.get("pnl")),
        overnight_qty=to_int(row.get("overnight_quantity")),
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("trade_id")),
        broker_order_id=text(row.get("order_id")),
        exchange_order_id=text(row.get("exchange_order_id")),
        quantity=to_int(row.get("quantity")),
        price=to_price(row.get("average_price")) or Decimal(0),
        at=ist_time(row.get("fill_timestamp") or row.get("exchange_timestamp"), TIME_FORMATS),
    )


MAX_MODIFICATIONS = 25


def modify_request(spec: OrderSpec) -> dict[str, str]:
    data = {
        "order_type": ORDER_TYPE[spec.order_type],
        "quantity": str(spec.quantity),
        "validity": spec.validity,
    }
    if spec.order_type in ("LIMIT", "SL"):
        data["price"] = str(spec.price)
    if spec.order_type in ("SL", "SL_M"):
        data["trigger_price"] = str(spec.trigger_price)
    if spec.order_type in ("MARKET", "SL_M"):
        data["market_protection"] = protection_value(spec)
    return data


class KiteOrders:
    broker = "kite"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self.route = route
        self._client = Pool(transport, route, timeout=TIMEOUT)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return protected_param(spec)

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client,
                    "POST",
                    f"/orders/{variety(spec)}",
                    **_access(credentials, session),
                    data=request(spec),
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        order_id = data.get("order_id") if isinstance(data, dict) else None
        if not order_id:
            raise UnreadableAnswer("Kite accepted the order but returned no order ID.", reply=answer.reply)
        return Placement(str(order_id))

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            rows = await _call(client, "GET", "/orders", **_access(credentials, session))
        return [normalise(row) for row in rows or [] if isinstance(row, dict) and row.get("order_id")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            rows = await _call(client, "GET", "/trades", **_access(credentials, session))
        return [normalise_trade(row) for row in rows or [] if isinstance(row, dict) and row.get("trade_id")]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            data = await _call(client, "GET", "/portfolio/positions", **_access(credentials, session))
        rows = data.get("net") if isinstance(data, dict) else None
        return [normalise_position(row) for row in rows or [] if isinstance(row, dict)]

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        async with self._client() as client:
            await _call(
                client,
                "PUT",
                f"/orders/{variety(spec)}/{quote(broker_order_id, safe='')}",
                **_access(credentials, session),
                data=modify_request(spec),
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
            await _call(
                client,
                "DELETE",
                f"/orders/{variety(spec)}/{quote(broker_order_id, safe='')}",
                **_access(credentials, session),
            )
