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
from .client import API, DATA, TIMEOUT, _answer, _auth, _call

ORDER_TYPE = {"LIMIT": 1, "MARKET": 2, "SL_M": 3, "SL": 4}
PRODUCT = {"INTRADAY": "INTRADAY", "DELIVERY": "CNC", "CARRYFORWARD": "MARGIN", "MTF": "MTF"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)
STATUS = StatusMap(
    "fyers",
    {
        "1": Status.CANCELLED,
        "2": Status.EXECUTED,
        "4": Status.PENDING,
        "5": Status.REJECTED,
        "6": Status.PENDING,
        "7": Status.CANCELLED,
    },
)
EXPIRED = "7"
STATUS_WORDS = {
    "1": "Cancelled",
    "2": "Filled",
    "3": "Not used",
    "4": "Transit",
    "5": "Rejected",
    "6": "Pending",
    "7": "Expired",
}
TIME_FORMATS = ("%d-%b-%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S")


def request(spec: OrderSpec) -> dict[str, Any]:
    return {
        "symbol": spec.symbol,
        "qty": spec.quantity,
        "type": ORDER_TYPE[spec.order_type],
        "side": 1 if spec.side == "BUY" else -1,
        "productType": PRODUCT[spec.product],
        "limitPrice": float(spec.price) if spec.price is not None else 0,
        "stopPrice": float(spec.trigger_price) if spec.trigger_price is not None else 0,
        "validity": spec.validity,
        "disclosedQty": 0,
        "offlineOrder": False,
        "stopLoss": 0,
        "takeProfit": 0,
        "orderTag": spec.client_id,
    }


def tag(value: Any) -> str | None:
    raw = text(value)
    if raw and ":" in raw:
        prefix, _, rest = raw.partition(":")
        if prefix.isdigit():
            return rest or None
    return raw


def normalise(row: dict[str, Any]) -> BrokerOrder:
    filled = to_int(row.get("filledQty"))
    quantity = to_int(row.get("qty"))
    raw = text(row.get("status"))
    status = STATUS(raw)
    pending, cancelled = quantities(status, quantity, filled, to_int(row.get("remainingQuantity")))
    placed = ist_time(row.get("orderDateTime"), TIME_FORMATS)
    exchange_id = text(row.get("exchOrdId"))
    message = safe_message(row.get("message"))
    if raw == EXPIRED and not message:
        message = "Expired"
    return BrokerOrder(
        broker_order_id=str(row.get("id")),
        client_id=tag(row.get("orderTag")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("tradedPrice")) if filled else None,
        exchange_order_id=exchange_id,
        placed_at=placed,
        exchange_at=placed if exchange_id else None,
        message=message,
        broker_status=STATUS_WORDS.get(raw or "", raw),
        price=to_price(row.get("limitPrice")),
        trigger_price=to_price(row.get("stopPrice")),
        instrument=ref(row),
        side=side_of(row.get("side")),
        product=ours(OUR_PRODUCT, row.get("productType")),
        order_type=ours(OUR_ORDER_TYPE, row.get("type")),
        validity=text(row.get("orderValidity")),
        after_market=row["offlineOrder"] if isinstance(row.get("offlineOrder"), bool) else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    symbol = text(row.get("symbol"))
    return BrokerRef(
        exchange=symbol.partition(":")[0] if symbol and ":" in symbol else None,
        token=text(row.get("fyToken")) or text(row.get("fytoken")),
        symbol=symbol,
    )


def optional_int(value: Any) -> int | None:
    return None if value is None else to_int(value)


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    carried_buy, carried_sell = row.get("cfBuyQty"), row.get("cfSellQty")
    overnight = None
    if carried_buy is not None or carried_sell is not None:
        overnight = to_int(carried_buy) - to_int(carried_sell)
    return BrokerPosition(
        instrument=ref(row),
        product=ours(OUR_PRODUCT, row.get("productType")),
        net_qty=to_int(row.get("netQty")),
        buy_qty=optional_int(row.get("buyQty")),
        sell_qty=optional_int(row.get("sellQty")),
        buy_avg=to_amount(row.get("buyAvg")),
        sell_avg=to_amount(row.get("sellAvg")),
        net_avg=to_amount(row.get("netAvg")),
        last_price=to_amount(row.get("ltp")),
        realised_pnl=to_amount(row.get("realized_profit")),
        unrealised_pnl=to_amount(row.get("unrealized_profit")),
        pnl=to_amount(row.get("pl")),
        overnight_qty=overnight,
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("tradeNumber")),
        broker_order_id=text(row.get("orderNumber")),
        exchange_order_id=text(row.get("exchangeOrderNo")),
        quantity=to_int(row.get("tradedQty")),
        price=to_price(row.get("tradePrice")) or Decimal(0),
        at=ist_time(row.get("orderDateTime"), TIME_FORMATS),
    )


def modify_request(spec: OrderSpec, broker_order_id: str) -> dict[str, Any]:
    return {
        "id": broker_order_id,
        "type": ORDER_TYPE[spec.order_type],
        "qty": spec.quantity,
        "limitPrice": float(spec.price) if spec.price is not None else 0,
        "stopPrice": float(spec.trigger_price) if spec.trigger_price is not None else 0,
    }


class FyersOrders:
    broker = "fyers"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self._pool = Pool(transport, route, timeout=TIMEOUT)
        self.route = route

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
            body, answer = await _answer(
                client,
                "GET",
                f"{DATA}/quotes",
                params={"symbols": spec.symbol},
                headers=_auth(credentials, session),
            )
        rows = body.get("d") or []
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        price = to_price((row.get("v") or {}).get("lp")) if row.get("s") == "ok" else None
        if price is None:
            raise BrokerError(
                "FYERS has no last price for this instrument, so a market order can't be priced.",
                reply=answer.reply,
            )
        return price

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                body, answer = await _answer(
                    client,
                    "POST",
                    f"{API}/orders/sync",
                    headers=_auth(credentials, session),
                    json=request(spec),
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                order_id = text((exc.body or {}).get("id"))
                return Placement(order_id, exc.message, exc.reply)
        order_id = text(body.get("id"))
        if not order_id:
            raise UnreadableAnswer("FYERS accepted the order but returned no order ID.", reply=answer.reply)
        return Placement(order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            body = await _call(client, "GET", f"{API}/orders", headers=_auth(credentials, session))
        rows = body.get("orderBook") or []
        return [normalise(row) for row in rows if isinstance(row, dict) and row.get("id")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            body = await _call(client, "GET", f"{API}/tradebook", headers=_auth(credentials, session))
        rows = body.get("tradeBook") or []
        return [normalise_trade(row) for row in rows if isinstance(row, dict) and row.get("tradeNumber")]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            body = await _call(client, "GET", f"{API}/positions", headers=_auth(credentials, session))
        rows = body.get("netPositions") or []
        return [normalise_position(row) for row in rows if isinstance(row, dict) and row.get("symbol")]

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
                f"{API}/orders/sync",
                json=modify_request(spec, broker_order_id),
                headers=_auth(credentials, session),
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
                f"{API}/orders/sync",
                json={"id": broker_order_id},
                headers=_auth(credentials, session),
            )
