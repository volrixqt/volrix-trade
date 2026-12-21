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
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    NotAtExchange,
    NotOpen,
    OrderSpec,
    Placement,
    StatusMap,
    ours,
    quantities,
    reverse,
    side_of,
    text,
    to_amount,
    to_int,
    to_price,
)
from . import api
from . import leverage as leverage_api

ORDERS = "/v2/orders"
HISTORY = "/v2/orders/history"
FILLS = "/v2/fills"
POSITIONS = "/v2/positions/margined"
SEGMENT = "DELTA_FO"
EXCHANGE = "DELTA"
PRODUCT = "CARRYFORWARD"
STOP_LOSS = "stop_loss_order"
OPEN_STATES = "open,pending"
OPEN_PAGE = 500
OPEN_PAGES = 10
HISTORY_PAGE = 50
FILLS_PAGE = 50
TRIGGER_METHOD = "last_traded_price"
NOT_OPEN = "open_order_not_found"

SIDE = {"BUY": "buy", "SELL": "sell"}
VALIDITY = {"DAY": "gtc", "IOC": "ioc"}
ORDER_TYPE = {"MARKET": "market_order", "LIMIT": "limit_order"}
STOP_ORDER_TYPE = {"MARKET": "SL_M", "LIMIT": "SL"}
OUR_VALIDITY = reverse(VALIDITY)
OUR_ORDER_TYPE = reverse(ORDER_TYPE)

STATUS = StatusMap(
    "delta",
    {
        "open": Status.PENDING,
        "pending": Status.PENDING,
        "closed": Status.EXECUTED,
        "cancelled": Status.CANCELLED,
    },
)


def request(spec: OrderSpec) -> dict[str, Any]:
    market = spec.order_type in ("MARKET", "SL_M")
    body: dict[str, Any] = {
        "product_id": int(spec.token),
        "size": spec.quantity,
        "side": SIDE[spec.side],
        "order_type": "market_order" if market else "limit_order",
        "time_in_force": VALIDITY[spec.validity],
        "client_order_id": spec.client_id,
    }
    if not market:
        body["limit_price"] = api.decimal_text(spec.price)
    if spec.order_type in ("SL", "SL_M"):
        body["stop_order_type"] = "stop_loss_order"
        body["stop_price"] = api.decimal_text(spec.trigger_price)
        body["stop_trigger_method"] = TRIGGER_METHOD
    return body


def edit_request(spec: OrderSpec, broker_order_id: str) -> dict[str, Any]:
    body: dict[str, Any] = {"id": int(broker_order_id), "product_id": int(spec.token), "size": spec.quantity}
    if spec.order_type in ("LIMIT", "SL"):
        body["limit_price"] = api.decimal_text(spec.price)
    if spec.order_type in ("SL", "SL_M"):
        body["stop_price"] = api.decimal_text(spec.trigger_price)
    return body


def cancel_request(spec: OrderSpec, broker_order_id: str | None) -> dict[str, Any]:
    if broker_order_id:
        return {"id": int(broker_order_id), "product_id": int(spec.token)}
    return {"client_order_id": spec.client_id, "product_id": int(spec.token)}


def map_status(raw: str) -> Status:
    return STATUS(raw)


def normalise(row: dict[str, Any]) -> BrokerOrder:
    quantity = to_int(row.get("size"))
    unfilled = row.get("unfilled_size")
    filled = max(quantity - to_int(unfilled), 0) if unfilled is not None else 0
    raw = text(row.get("state"))
    status = map_status(raw or "")
    pending, cancelled = quantities(status, quantity, filled, None if unfilled is None else to_int(unfilled))
    order_id = str(row.get("id"))
    return BrokerOrder(
        broker_order_id=order_id,
        client_id=text(row.get("client_order_id")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("average_fill_price")) if filled else None,
        exchange_order_id=order_id,
        placed_at=api.micros_or_iso(row.get("created_at")),
        exchange_at=api.micros_or_iso(row.get("updated_at")),
        message=safe_message(row.get("cancellation_reason")),
        broker_status=raw,
        price=to_price(row.get("limit_price")),
        trigger_price=to_price(row.get("stop_price")),
        instrument=ref(row),
        side=side_of(row.get("side")),
        product=PRODUCT,
        order_type=order_type(row),
        validity=ours(OUR_VALIDITY, row.get("time_in_force")),
        after_market=False,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    product_id = text(row.get("product_id"))
    return BrokerRef(
        exchange=EXCHANGE,
        token=product_id,
        symbol=text(row.get("product_symbol")),
        key=f"{SEGMENT}:{product_id}" if product_id and product_id.isdigit() else None,
    )


def order_type(row: dict[str, Any]) -> str | None:
    word = ours(OUR_ORDER_TYPE, row.get("order_type"))
    stop = text(row.get("stop_order_type"))
    if not stop:
        return word
    return STOP_ORDER_TYPE.get(word or "", word) if stop == STOP_LOSS else stop


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    realised = to_amount(row.get("realized_pnl"))
    unrealised = to_amount(row.get("unrealized_pnl"))
    return BrokerPosition(
        instrument=ref(row),
        product=PRODUCT,
        net_qty=to_int(row.get("size")),
        net_avg=to_amount(row.get("entry_price")),
        last_price=to_amount(row.get("mark_price")),
        realised_pnl=realised,
        unrealised_pnl=unrealised,
        pnl=realised + unrealised if realised is not None and unrealised is not None else None,
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    order_id = text(row.get("order_id"))
    return BrokerTrade(
        trade_id=str(row.get("id")),
        broker_order_id=order_id,
        exchange_order_id=order_id,
        quantity=to_int(row.get("size")),
        price=to_price(row.get("price")) or Decimal(0),
        at=api.micros_or_iso(row.get("created_at")),
    )


def rows_of(result: Any) -> list[dict[str, Any]]:
    return [row for row in result or [] if isinstance(row, dict) and row.get("id") is not None]


def merge_books(open_rows: list[dict[str, Any]], history_rows: list[dict[str, Any]]) -> list[BrokerOrder]:
    merged: dict[str, dict[str, Any]] = {str(row["id"]): row for row in open_rows}
    for row in history_rows:
        merged[str(row["id"])] = row
    return [normalise(row) for row in merged.values()]


class DeltaOrders:
    broker = "delta"
    cancels_by_client_id = True

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._pool = Pool(transport, route, timeout=api.TIMEOUT)

    def _client(self):
        return self._pool()

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return spec

    async def leverage(
        self, credentials: dict[str, str], session: Session, spec: OrderSpec
    ) -> leverage_api.Leverage:
        async with self._client() as client:
            return await leverage_api.read(client, credentials, int(spec.token))

    async def set_leverage(
        self, credentials: dict[str, str], session: Session, spec: OrderSpec, value: Decimal
    ) -> leverage_api.Leverage:
        async with self._client() as client:
            return await leverage_api.change(client, credentials, int(spec.token), value)

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                data, answer = await api.send(client, "POST", ORDERS, credentials, payload=request(spec))
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        order_id = data.get("id") if isinstance(data, dict) else None
        if order_id is None:
            raise UnreadableAnswer("Delta accepted the order but returned no order id.", reply=answer.reply)
        row = normalise(data) if text(data.get("state")) and data.get("size") is not None else None
        return Placement(str(order_id), row=row)

    async def _open_rows(
        self, client: httpx.AsyncClient, credentials: dict[str, str]
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        params: dict[str, Any] = {"states": OPEN_STATES, "page_size": OPEN_PAGE}
        for _ in range(OPEN_PAGES):
            body = await api.call(client, "GET", ORDERS, credentials, params=params, whole=True)
            rows.extend(rows_of(body.get("result")))
            after = text((body.get("meta") or {}).get("after"))
            if not after:
                break
            params = {**params, "after": after}
        return rows

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            open_rows = await self._open_rows(client, credentials)
            history = await api.call(client, "GET", HISTORY, credentials, params={"page_size": HISTORY_PAGE})
        return merge_books(open_rows, rows_of(history))

    async def orders_by_id(
        self, credentials: dict[str, str], session: Session, order_ids: list[str]
    ) -> list[BrokerOrder]:
        rows: list[dict[str, Any]] = []
        async with self._client() as client:
            for order_id in order_ids:
                try:
                    body = await api.call(client, "GET", f"{ORDERS}/{order_id}", credentials, whole=True)
                except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                    raise
                except BrokerError:
                    continue
                rows.extend(rows_of([body.get("result")]))
        return [normalise(row) for row in rows]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            fills = await api.call(client, "GET", FILLS, credentials, params={"page_size": FILLS_PAGE})
        return [normalise_trade(row) for row in rows_of(fills)]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            rows = await api.call(client, "GET", POSITIONS, credentials)
        return [
            normalise_position(row)
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and row.get("product_id") is not None
        ]

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        async with self._client() as client:
            await api.call(client, "PUT", ORDERS, credentials, payload=edit_request(spec, broker_order_id))

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str | None,
        exchange_order_id: str | None,
    ) -> None:
        async with self._client() as client:
            try:
                await api.call(
                    client, "DELETE", ORDERS, credentials, payload=cancel_request(spec, broker_order_id)
                )
            except BrokerError as exc:
                if api.key_of(api.error_code(exc.body)) != NOT_OPEN:
                    raise
                if broker_order_id:
                    raise NotOpen(exc.message, status=exc.status, body=exc.body, reply=exc.reply) from None
                raise NotAtExchange(
                    f"Delta has no open order {spec.client_id} yet.", reply=exc.reply
                ) from None
