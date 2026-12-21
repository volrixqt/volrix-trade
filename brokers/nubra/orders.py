from __future__ import annotations

from decimal import Decimal
from typing import Any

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
    broker_reply,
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
)
from . import api

CREATE = "sentinel/orders/create"
MODIFY = "sentinel/orders/modify"
CANCEL = "sentinel/orders/cancel"
ORDERS = "sentinel/orders"
POSITIONS = "sentinel/portfolio/positions"

PRODUCT = {"INTRADAY": "IDAY", "DELIVERY": "CNC", "CARRYFORWARD": "CNC"}
OUR_PRODUCT = reverse(PRODUCT)
DERIVATIVES = {"FUT", "OPT"}
EQUITY_EXCHANGES = {"NSE", "BSE"}
FO_EXCHANGES = {"NSE", "BSE", "MCX"}
EXECUTION_MODE = "ENTRY"
STOP_TRIGGER = {"BUY": "atOrAbove", "SELL": "atOrBelow"}
BUCKETS = {
    "open": "OPEN",
    "executed": "EXECUTED",
    "cancelled": "CANCELLED",
    "expired": "EXPIRED",
    "rejected": "REJECTED",
    "gtt": "GTE",
}
EXPIRED = {"expired", "intent_order_status_expired"}

STATUS = StatusMap(
    "nubra",
    {
        "OPEN": Status.PENDING,
        "GTE": Status.PENDING,
        "EXECUTED": Status.EXECUTED,
        "CANCELLED": Status.CANCELLED,
        "EXPIRED": Status.CANCELLED,
        "REJECTED": Status.REJECTED,
        "INTENT_ORDER_STATUS_OPEN": Status.PENDING,
        "INTENT_ORDER_STATUS_GTE": Status.PENDING,
        "INTENT_ORDER_STATUS_EXECUTED": Status.EXECUTED,
        "INTENT_ORDER_STATUS_CANCELLED": Status.CANCELLED,
        "INTENT_ORDER_STATUS_EXPIRED": Status.CANCELLED,
        "INTENT_ORDER_STATUS_REJECTED": Status.REJECTED,
    },
)


def order_number(value: str) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        raise BrokerError(f"{value!r} isn't a Nubra order ID.") from None


def entry(spec: OrderSpec) -> dict[str, Any]:
    if spec.order_type not in ("MARKET", "LIMIT", "SL"):
        raise ValueError("Nubra SL-M orders must be converted to SL first (prepare)")
    market = spec.order_type == "MARKET"
    data: dict[str, Any] = {
        "deliveryType": PRODUCT[spec.product],
        "priceType": "MARKET" if market else "LIMIT",
        "validityType": "IOC" if market else spec.validity,
        "executionMode": EXECUTION_MODE,
    }
    if not market:
        data["entryPrice"] = api.paise(spec.price)
    if spec.order_type == "SL":
        trigger = {STOP_TRIGGER[spec.side]: {"value": api.paise(spec.trigger_price)}}
        data["entryConfig"] = {"triggers": {"ltp": trigger}}
    return data


def request(spec: OrderSpec) -> dict[str, Any]:
    order = {
        "refId": order_number(spec.token),
        "qty": spec.quantity,
        "side": spec.side,
        "isMultiLeg": False,
        **entry(spec),
        "stratTags": [spec.client_id],
    }
    return {"orders": [order]}


def modify_request(spec: OrderSpec, broker_order_id: str) -> dict[str, Any]:
    return {"orders": [{"orderId": order_number(broker_order_id), **entry(spec)}]}


def cancel_request(broker_order_id: str) -> dict[str, Any]:
    return {"orders": [{"orderId": order_number(broker_order_id)}]}


def tag(row: dict[str, Any]) -> str | None:
    tags = row.get("stratTags")
    if isinstance(tags, list):
        return next((text(item) for item in tags if text(item)), None)
    return text(tags)


def exchange_order_id(row: dict[str, Any]) -> str | None:
    ids = row.get("exchangeOrderIds")
    if not isinstance(ids, dict) or not ids:
        return None
    found = ids.get(str(row.get("refId")))
    if found is None:
        found = next(iter(ids.values()))
    if isinstance(found, list):
        found = found[0] if found else None
    out = text(found)
    return None if out in (None, "0") else out


def trigger_price(row: dict[str, Any]) -> Decimal | None:
    config = row.get("entryConfig")
    conditions = config.get("conditions") if isinstance(config, dict) else None
    if not isinstance(conditions, list):
        return None
    for condition in conditions:
        if isinstance(condition, dict) and condition.get("threshold") not in (None, ""):
            return api.rupees(condition.get("threshold"))
    return None


def raw_status(row: dict[str, Any], bucket: str | None = None) -> str | None:
    return text(row.get("status")) or text(row.get("orderStatus")) or BUCKETS.get((bucket or "").lower())


def reason(row: dict[str, Any], raw: str | None) -> str | None:
    message = safe_message(row.get("rejectionMsg"))
    if message:
        return message
    return "Expired" if StatusMap.key(raw) in EXPIRED else None


def normalise(row: dict[str, Any], bucket: str | None = None) -> BrokerOrder:
    quantity = to_int(row.get("orderQty"))
    filled = to_int(row.get("filledQty"))
    raw = raw_status(row, bucket)
    status = STATUS(raw)
    pending, cancelled = quantities(status, quantity, filled, None)
    stamps = row.get("timestamps") if isinstance(row.get("timestamps"), dict) else {}
    return BrokerOrder(
        broker_order_id=str(row.get("intentOrderId")),
        client_id=tag(row),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=api.rupees(row.get("filledPrice")) if filled else None,
        exchange_order_id=exchange_order_id(row),
        placed_at=api.iso_time(stamps.get("intentCreatedAt")),
        exchange_at=api.iso_time(stamps.get("filledAt") or stamps.get("lastUpdatedAt")),
        message=reason(row, raw),
        broker_status=raw,
        price=api.rupees(row.get("orderPrice")),
        trigger_price=trigger_price(row),
        instrument=order_ref(row),
        side=side_of(unprefixed(row.get("side"), "ORDER_SIDE_")),
        product=product(row.get("deliveryType"), kind(instrument_of(row))),
        order_type=order_type(row),
        validity=text(row.get("validityType")),
        after_market=True if (text(row.get("validityType")) or "").upper() == "AMO" else None,
    )


def unprefixed(value: Any, prefix: str) -> str | None:
    word = text(value)
    return word.upper().removeprefix(prefix) if word else None


def amount(value: Any) -> Decimal | None:
    paise = to_amount(value)
    return paise / 100 if paise is not None else None


def instrument_of(row: dict[str, Any]) -> dict[str, Any]:
    source = row
    legs = row.get("legs")
    if not text(row.get("refId")):
        if not (isinstance(legs, list) and len(legs) == 1 and isinstance(legs[0], dict)):
            return {}
        source = legs[0]
    data = source.get("refData")
    out = {key: value for key, value in (data if isinstance(data, dict) else {}).items() if value is not None}
    out["refId"] = source.get("refId")
    out.setdefault("exchange", row.get("exchange"))
    return out


def kind(data: dict[str, Any]) -> str | None:
    word = text(data.get("derivativeType")) or text(data.get("assetType"))
    return word.upper() if word else None


def our_key(exchange: str | None, derivative: str | None, exchange_token: str | None) -> str | None:
    if not exchange or not exchange_token:
        return None
    if derivative == "STOCK" and exchange in EQUITY_EXCHANGES:
        return f"{exchange}_EQ:{exchange_token}"
    if derivative in DERIVATIVES and exchange in FO_EXCHANGES:
        return f"{exchange}_FO:{exchange_token}"
    return None


def ref(data: dict[str, Any], symbol: Any) -> BrokerRef:
    exchange = (text(data.get("exchange")) or "").upper() or None
    return BrokerRef(
        exchange=exchange,
        token=text(data.get("refId")),
        symbol=text(symbol),
        key=our_key(exchange, kind(data), text(data.get("token"))),
    )


def order_ref(row: dict[str, Any]) -> BrokerRef | None:
    data = instrument_of(row)
    if not text(data.get("refId")):
        return None
    return ref(data, data.get("stockName"))


def product(raw: Any, derivative: str | None) -> str | None:
    word = ours(OUR_PRODUCT, unprefixed(raw, "ORDER_DELIVERY_TYPE_"))
    return "CARRYFORWARD" if word == "DELIVERY" and derivative in DERIVATIVES else word


def order_type(row: dict[str, Any]) -> str | None:
    word = (text(row.get("priceType")) or "").upper() or None
    if word is not None and trigger_price(row) is not None:
        return {"LIMIT": "SL", "MARKET": "SL_M"}.get(word, word)
    return word


def net_quantity(row: dict[str, Any]) -> int:
    net = to_int(first(row, "netQty", "netQuantity"))
    if net > 0 and unprefixed(row.get("orderSide"), "ORDER_SIDE_") == "SELL":
        return -net
    return net


def first(row: dict[str, Any], *names: str) -> Any:
    return next((row[name] for name in names if row.get(name) is not None), None)


def optional_int(value: Any) -> int | None:
    return None if value is None else to_int(value)


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    return BrokerPosition(
        instrument=ref(row, row.get("symbol")),
        product=product(row.get("deliveryType"), kind(row)),
        net_qty=net_quantity(row),
        buy_qty=optional_int(first(row, "buyQty", "buyQuantity")),
        sell_qty=optional_int(first(row, "sellQty", "sellQuantity")),
        buy_avg=amount(row.get("avgBuyPrice")),
        sell_avg=amount(row.get("avgSellPrice")),
        net_avg=amount(row.get("avgPrice")),
        last_price=amount(first(row, "ltp", "lastTradedPrice")),
        pnl=amount(row.get("pnl")),
    )


def position_rows(body: Any) -> list[dict[str, Any]]:
    portfolio = body.get("portfolio") if isinstance(body, dict) else None
    rows = portfolio.get("positions") if isinstance(portfolio, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        row for row in rows if isinstance(row, dict) and (text(row.get("refId")) or text(row.get("symbol")))
    ]


def book_rows(body: Any) -> list[tuple[str | None, dict[str, Any]]]:
    orders = body.get("orders") if isinstance(body, dict) else None
    found: list[tuple[str | None, dict[str, Any]]] = []
    if isinstance(orders, dict):
        for bucket, rows in orders.items():
            if isinstance(rows, list):
                found += [(str(bucket), row) for row in rows if isinstance(row, dict)]
    elif isinstance(orders, list):
        found = [(None, row) for row in orders if isinstance(row, dict)]
    return [(bucket, row) for bucket, row in found if text(row.get("intentOrderId"))]


def created(body: Any) -> dict[str, Any]:
    rows = body.get("orders") if isinstance(body, dict) else None
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    return {}


class NubraOrders:
    broker = "nubra"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._pool = Pool(transport, route, timeout=api.TIMEOUT)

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
            body, answer = await api.send(
                client, "GET", f"orderbooks/{spec.token}", credentials, session, params={"levels": 1}
            )
        book = body.get("orderBook") if isinstance(body, dict) else None
        price = api.rupees(book.get("ltp")) if isinstance(book, dict) else None
        if price is None:
            raise BrokerError(
                "Nubra has no last price for this instrument, so a market order can't be priced.",
                reply=answer.reply,
            )
        return price

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                body, answer = await api.send(
                    client, "POST", CREATE, credentials, session, json=request(spec)
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        row = created(body)
        broker_order_id = text(row.get("intentOrderId"))
        if not broker_order_id:
            raise UnreadableAnswer("Nubra accepted the order but returned no order ID.", reply=answer.reply)
        raw = raw_status(row)
        if raw and STATUS(raw) == Status.REJECTED:
            return Placement(
                broker_order_id,
                reason(row, raw) or "Nubra rejected the order.",
                broker_reply("nubra", answer.response, api.error_code(body), row.get("rejectionMsg")),
            )
        return Placement(broker_order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            body = await api.call(client, "GET", ORDERS, credentials, session)
        return [normalise(row, bucket) for bucket, row in book_rows(body)]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        return []

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            body = await api.call(client, "GET", POSITIONS, credentials, session)
        return [normalise_position(row) for row in position_rows(body)]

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
                client, "POST", MODIFY, credentials, session, json=modify_request(spec, broker_order_id)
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
            await api.call(client, "POST", CANCEL, credentials, session, json=cancel_request(broker_order_id))
