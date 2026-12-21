from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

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
from .client import API, HFT, TIMEOUT, _answer, _call

log = logging.getLogger("volrix.brokers")

MIN_PROTECTION = Decimal("1")
MAX_PROTECTION = Decimal("25")
ORDER_TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "SL", "SL_M": "SL-M"}
PRODUCT = {"INTRADAY": "I", "DELIVERY": "D", "CARRYFORWARD": "D", "MTF": "MTF"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)
KEYED_SEGMENTS = frozenset({"NSE_FO", "BSE_FO", "MCX_FO"})

STATUS = StatusMap(
    "upstox",
    {
        "validation pending": Status.PENDING,
        "modify pending": Status.PENDING,
        "trigger pending": Status.PENDING,
        "put order req received": Status.PENDING,
        "modify after market order req received": Status.PENDING,
        "open": Status.PENDING,
        "modify validation pending": Status.PENDING,
        "after market order req received": Status.PENDING,
        "modified": Status.PENDING,
        "not cancelled": Status.PENDING,
        "cancel pending": Status.PENDING,
        "open pending": Status.PENDING,
        "not modified": Status.PENDING,
        "complete": Status.EXECUTED,
        "cancelled": Status.CANCELLED,
        "cancelled after market order": Status.CANCELLED,
        "rejected": Status.REJECTED,
    },
)
TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S")


def number(value: Decimal | None) -> float:
    return float(value) if value is not None else 0


def request(spec: OrderSpec) -> dict[str, Any]:
    data: dict[str, Any] = {
        "quantity": spec.quantity,
        "product": PRODUCT[spec.product],
        "validity": spec.validity,
        "price": number(spec.price) if spec.order_type in ("LIMIT", "SL") else 0,
        "tag": spec.client_id,
        "instrument_token": spec.token,
        "order_type": ORDER_TYPE[spec.order_type],
        "transaction_type": spec.side,
        "disclosed_quantity": 0,
        "trigger_price": number(spec.trigger_price) if spec.order_type in ("SL", "SL_M") else 0,
        "is_amo": spec.after_market,
        "slice": False,
    }
    if spec.order_type in ("MARKET", "SL_M"):
        data["market_protection"] = protection_value(spec)
    return data


def protection_value(spec: OrderSpec) -> int | float:
    percent = spec.protection or protection.market_percent(spec.instrument_type)
    value = min(max(percent, MIN_PROTECTION), MAX_PROTECTION)
    return int(value) if value == value.to_integral_value() else float(value)


def modify_request(spec: OrderSpec, broker_order_id: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "order_id": broker_order_id,
        "order_type": ORDER_TYPE[spec.order_type],
        "validity": spec.validity,
        "price": number(spec.price) if spec.order_type in ("LIMIT", "SL") else 0,
        "trigger_price": number(spec.trigger_price) if spec.order_type in ("SL", "SL_M") else 0,
    }
    if spec.order_type in ("MARKET", "SL_M"):
        data["market_protection"] = protection_value(spec)
    return data


def map_status(raw: str) -> Status:
    return STATUS(raw)


def normalise(row: dict[str, Any]) -> BrokerOrder:
    filled = to_int(row.get("filled_quantity"))
    quantity = to_int(row.get("quantity"))
    raw = text(row.get("status"))
    status = map_status(raw or "")
    pending, cancelled = quantities(status, quantity, filled, to_int(row.get("pending_quantity")))
    return BrokerOrder(
        broker_order_id=str(row.get("order_id")),
        client_id=text(row.get("tag")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("average_price")) if filled else None,
        exchange_order_id=text(row.get("exchange_order_id")),
        placed_at=ist_time(row.get("order_timestamp"), TIME_FORMATS),
        exchange_at=ist_time(row.get("exchange_timestamp"), TIME_FORMATS),
        message=safe_message(row.get("status_message")) or safe_message(row.get("status_message_raw")),
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("trigger_price")),
        instrument=ref(row),
        side=side_of(row.get("transaction_type")),
        product=our_product(row),
        order_type=ours(OUR_ORDER_TYPE, row.get("order_type")),
        validity=text(row.get("validity")),
        after_market=row["is_amo"] if isinstance(row.get("is_amo"), bool) else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    token = text(row.get("instrument_token"))
    segment, _, code = (token or "").partition("|")
    return BrokerRef(
        exchange=segment or None,
        token=token,
        symbol=text(row.get("trading_symbol")) or text(row.get("tradingsymbol")),
        key=f"{segment}:{code}" if segment in KEYED_SEGMENTS and code.isdigit() else None,
    )


def our_product(row: dict[str, Any]) -> str | None:
    product = ours(OUR_PRODUCT, row.get("product"))
    segment = (text(row.get("instrument_token")) or "").partition("|")[0]
    derivative = bool(segment) and not segment.endswith("_EQ")
    return "CARRYFORWARD" if product == "DELIVERY" and derivative else product


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    return BrokerPosition(
        instrument=ref(row),
        product=our_product(row),
        net_qty=to_int(row.get("quantity")),
        buy_qty=to_int(row.get("day_buy_quantity")) + to_int(row.get("overnight_buy_quantity")),
        sell_qty=to_int(row.get("day_sell_quantity")) + to_int(row.get("overnight_sell_quantity")),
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
        at=ist_time(row.get("exchange_timestamp"), TIME_FORMATS),
    )


class UpstoxOrders:
    broker = "upstox"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._pool = Pool(transport, route, timeout=TIMEOUT)

    def _client(self):
        return self._pool()

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return protected_param(spec)

    async def warm(self, credentials: dict[str, str], session: Session) -> None:
        async with self._client() as client:
            response = await client.request("GET", f"{HFT}/")
            await response.aclose()

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client, "POST", f"{HFT}/v3/order/place", session=session, json=request(spec)
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        ids = data.get("order_ids") if isinstance(data, dict) else None
        ids = [text(i) for i in ids if text(i)] if isinstance(ids, list) else []
        if not ids:
            raise UnreadableAnswer("Upstox accepted the order but returned no order ID.", reply=answer.reply)
        if len(ids) > 1:
            log.warning(
                "Upstox returned %d order ids for one unsliced order %s: %s", len(ids), spec.client_id, ids
            )
        return Placement(ids[0])

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            rows = await _call(client, "GET", f"{API}/v2/order/retrieve-all", session=session)
        rows = rows if isinstance(rows, list) else []
        return [normalise(row) for row in rows if isinstance(row, dict) and row.get("order_id")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            rows = await _call(client, "GET", f"{API}/v2/order/trades/get-trades-for-day", session=session)
        rows = rows if isinstance(rows, list) else []
        return [normalise_trade(row) for row in rows if isinstance(row, dict) and row.get("trade_id")]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            rows = await _call(client, "GET", f"{API}/v2/portfolio/short-term-positions", session=session)
        rows = rows if isinstance(rows, list) else []
        return [normalise_position(row) for row in rows if isinstance(row, dict)]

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
                f"{HFT}/v3/order/modify",
                session=session,
                json=modify_request(spec, broker_order_id),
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
                f"{HFT}/v3/order/cancel",
                session=session,
                params={"order_id": broker_order_id},
            )
