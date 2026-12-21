from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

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
from ..shared.capabilities import QUOTES
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    OrderSpec,
    Placement,
    StatusMap,
    ist_time,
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
from .client import API, PAISE, TIMEOUT, _answer, _auth, _call, exchange_id

ORDER_TYPE = {"MARKET": "MKT", "LIMIT": "LMT", "SL": "SL-LMT", "SL_M": "SL-MKT"}
PRODUCT = {"INTRADAY": "I", "DELIVERY": "C", "CARRYFORWARD": "M"}
SIDE = {"BUY": "B", "SELL": "S"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)
AFTER_MARKET = "AFTER_MARKET_ORDER_REQ_RECEIVED"
UNIT_EXCHANGES = frozenset({"NSE", "BSE", "NFO", "BFO"})

STATUS = StatusMap(
    "arrow",
    {
        "PENDING": Status.PENDING,
        "PENDINGNEW": Status.PENDING,
        "PENDING_NEW": Status.PENDING,
        "OPEN": Status.PENDING,
        "PARTIALLY_FILLED": Status.PENDING,
        "TRIGGER_PENDING": Status.PENDING,
        "AFTER_MARKET_ORDER_REQ_RECEIVED": Status.PENDING,
        "COMPLETE": Status.EXECUTED,
        "CANCELLED": Status.CANCELLED,
        "REJECTED": Status.REJECTED,
    },
)
TIME_FORMATS = ("%Y-%m-%dT%H:%M:%S",)


def request(spec: OrderSpec) -> dict[str, Any]:
    return {
        "exchange": spec.exchange,
        "symbol": spec.symbol,
        "quantity": str(spec.quantity),
        "transactionType": SIDE[spec.side],
        "order": ORDER_TYPE[spec.order_type],
        "product": PRODUCT[spec.product],
        "price": str(spec.price) if spec.order_type in ("LIMIT", "SL") else "0",
        "validity": spec.validity,
        "triggerPrice": str(spec.trigger_price) if spec.order_type in ("SL", "SL_M") else "0",
        "disclosedQty": "0",
        "remarks": spec.client_id,
        "mpp": spec.order_type in ("MARKET", "SL_M"),
    }


def map_status(raw: str) -> Status:
    return STATUS(raw)


def normalise(row: dict[str, Any]) -> BrokerOrder:
    quantity = to_int(row.get("quantity"))
    filled = to_int(row.get("cumulativeFillQty"))
    raw = text(row.get("orderStatus"))
    status = map_status(raw or "")
    leaves = row.get("leavesQuantity")
    pending, cancelled = quantities(status, quantity, filled, None if leaves is None else to_int(leaves))
    if status == Status.CANCELLED and row.get("cancelQuantity") is not None:
        cancelled = to_int(row.get("cancelQuantity"))
    message = safe_message(row.get("rejectReason"))
    if message is None and StatusMap.key(row.get("reportType")) == "expired":
        message = "Expired"
    return BrokerOrder(
        broker_order_id=str(row.get("id")),
        client_id=text(row.get("remarks")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("averagePrice")) if filled else None,
        exchange_order_id=exchange_id(row.get("exchangeOrderID")),
        placed_at=ist_time(row.get("orderTime"), TIME_FORMATS),
        exchange_at=ist_time(row.get("exchangeUpdateTime") or row.get("exchangeTime"), TIME_FORMATS),
        message=message,
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("orderTriggerPrice")),
        instrument=ref(row),
        side=side_of(row.get("transactionType")),
        product=ours(OUR_PRODUCT, row.get("product")),
        order_type=ours(OUR_ORDER_TYPE, row.get("order")),
        validity=text(row.get("validity")),
        after_market=True if StatusMap.key(raw) == StatusMap.key(AFTER_MARKET) else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    return BrokerRef(
        exchange=text(row.get("exchange")),
        token=text(row.get("token")),
        symbol=text(row.get("symbol")),
    )


def average(amount: Decimal | None, quantity: int) -> Decimal | None:
    return amount / quantity if amount is not None and quantity else None


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    net = to_int(row.get("qty"))
    bought = to_int(row.get("dayBuyQty")) + to_int(row.get("carryForwardBuyQty"))
    sold = to_int(row.get("daySellQty")) + to_int(row.get("carryForwardSellQty"))
    buy_amount = total(row.get("dayBuyAmount"), row.get("carryForwardBuyAmount"))
    sell_amount = total(row.get("daySellAmount"), row.get("carryForwardSellAmount"))
    last = to_price(row.get("ltp"))
    realised = to_amount(row.get("realisedPnL"))
    unrealised = to_amount(row.get("unrealisedMarkToMarket"))
    if realised is not None and unrealised is not None:
        pnl = realised + unrealised
    elif buy_amount is None or sell_amount is None:
        pnl = None
    elif net == 0:
        pnl = sell_amount - buy_amount
    elif last is not None and text(row.get("exchange")) in UNIT_EXCHANGES:
        pnl = sell_amount - buy_amount + net * last
    else:
        pnl = None
    carried = [row.get(field) for field in ("carryForwardBuyQty", "carryForwardSellQty")]
    return BrokerPosition(
        instrument=ref(row),
        product=ours(OUR_PRODUCT, row.get("product")),
        net_qty=net,
        buy_qty=bought,
        sell_qty=sold,
        buy_avg=average(buy_amount, bought),
        sell_avg=average(sell_amount, sold),
        net_avg=to_amount(row.get("avgPrice")),
        last_price=last,
        realised_pnl=realised,
        unrealised_pnl=unrealised,
        pnl=pnl,
        overnight_qty=to_int(carried[0]) - to_int(carried[1]) if any(map(text, carried)) else None,
    )


def total(*values: Any) -> Decimal | None:
    amounts = [amount for amount in map(to_amount, values) if amount is not None]
    return sum(amounts, Decimal(0)) if amounts else None


def epoch(value: Any) -> datetime | None:
    seconds = to_int(value)
    return datetime.fromtimestamp(seconds, UTC) if seconds > 0 else None


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("fillID")),
        broker_order_id=text(row.get("id")),
        exchange_order_id=exchange_id(row.get("exchangeOrderID")),
        quantity=to_int(row.get("fillQuantity")),
        price=to_price(row.get("fillPrice")) or Decimal(0),
        at=epoch(row.get("fillTime")),
    )


def order_path(broker_order_id: str) -> str:
    return API + f"/order/regular/{quote(broker_order_id, safe='')}"


class ArrowOrders:
    broker = "arrow"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._pool = Pool(transport, route, timeout=TIMEOUT)

    def _client(self):
        return self._pool()

    async def aclose(self) -> None:
        await self._pool.aclose()

    def prepare_category(self, spec: OrderSpec) -> str | None:
        return QUOTES if needs_quote(spec) else None

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return await protected_limit(spec, lambda: self.last_price(credentials, session, spec))

    async def last_price(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Decimal:
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                API + "/info/quotes/ltp",
                headers=_auth(credentials, session),
                json=[{"exchange": spec.exchange, "symbol": spec.symbol}],
            )
        rows = [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
        row = next((r for r in rows if text(r.get("token")) == spec.token), rows[0] if len(rows) == 1 else {})
        paise = to_price(row.get("ltp"))
        if paise is None:
            raise BrokerError(
                "Arrow has no last price for this instrument, so a market order can't be priced.",
                reply=answer.reply,
            )
        return (paise / PAISE).normalize()

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client,
                    "POST",
                    API + "/order/regular",
                    headers=_auth(credentials, session),
                    json=request(spec),
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        order_id = data.get("orderNo") if isinstance(data, dict) else None
        if not order_id:
            raise UnreadableAnswer(
                "Arrow accepted the order but returned no order number.", reply=answer.reply
            )
        return Placement(str(order_id))

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            rows = await _call(client, "GET", API + "/user/orders", headers=_auth(credentials, session))
        return [normalise(row) for row in rows or [] if isinstance(row, dict) and row.get("id")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            rows = await _call(client, "GET", API + "/user/trades", headers=_auth(credentials, session))
        return [normalise_trade(row) for row in rows or [] if isinstance(row, dict) and row.get("fillID")]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            rows = await _call(client, "GET", API + "/user/positions", headers=_auth(credentials, session))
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
                "PATCH",
                order_path(broker_order_id),
                headers=_auth(credentials, session),
                json=request(spec),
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
            await _call(client, "DELETE", order_path(broker_order_id), headers=_auth(credentials, session))
