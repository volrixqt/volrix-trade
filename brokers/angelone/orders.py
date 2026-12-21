from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from core.trading.orders import Status

from ..network.http import Pool
from ..network.route import Route
from ..shared.base import (
    IST,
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
from .client import API, TIMEOUT, _answer, _call

ORDER_TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "STOPLOSS_LIMIT", "SL_M": "STOPLOSS_MARKET"}
PRODUCT = {"INTRADAY": "INTRADAY", "DELIVERY": "DELIVERY", "CARRYFORWARD": "CARRYFORWARD"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)
SEGMENTS = {"NSE": "NSE_EQ", "BSE": "BSE_EQ", "NFO": "NSE_FO", "BFO": "BSE_FO", "MCX": "MCX_FO"}
TIME_FORMATS = ("%d-%b-%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S")


def variety(spec: OrderSpec) -> str:
    return "STOPLOSS" if spec.order_type in ("SL", "SL_M") else "NORMAL"


def request(spec: OrderSpec) -> dict[str, str]:
    return {
        "variety": variety(spec),
        "tradingsymbol": spec.symbol,
        "symboltoken": spec.token,
        "transactiontype": spec.side,
        "exchange": spec.exchange,
        "ordertype": ORDER_TYPE[spec.order_type],
        "producttype": PRODUCT[spec.product],
        "duration": spec.validity,
        "price": str(spec.price) if spec.price is not None else "0",
        "triggerprice": str(spec.trigger_price) if spec.trigger_price is not None else "0",
        "squareoff": "0",
        "stoploss": "0",
        "quantity": str(spec.quantity),
        "ordertag": spec.client_id,
    }


STATUS = StatusMap(
    "angelone",
    {
        "put order req received": Status.PENDING,
        "validation pending": Status.PENDING,
        "open pending": Status.PENDING,
        "modify validation pending": Status.PENDING,
        "modify pending": Status.PENDING,
        "trigger pending": Status.PENDING,
        "cancel pending": Status.PENDING,
        "after market order req received": Status.PENDING,
        "modify after market order req received": Status.PENDING,
        "amo req received": Status.PENDING,
        "open": Status.PENDING,
        "modified": Status.PENDING,
        "not modified": Status.PENDING,
        "not cancelled": Status.PENDING,
        "complete": Status.EXECUTED,
        "cancelled": Status.CANCELLED,
        "cancelled after market order": Status.CANCELLED,
        "rejected": Status.REJECTED,
    },
)


def map_status(raw: str) -> Status:
    return STATUS(raw)


def raw_status(row: dict[str, Any]) -> str | None:
    return text(row.get("orderstatus")) or text(row.get("status"))


def normalise(row: dict[str, Any]) -> BrokerOrder:
    filled = to_int(row.get("filledshares"))
    quantity = to_int(row.get("quantity"))
    raw = raw_status(row)
    status = map_status(raw or "")
    pending, cancelled = quantities(status, quantity, filled, to_int(row.get("unfilledshares")))
    order_variety = (text(row.get("variety")) or "").upper()
    return BrokerOrder(
        broker_order_id=str(row.get("orderid")),
        client_id=text(row.get("ordertag")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("averageprice")) if filled else None,
        exchange_order_id=text(row.get("exchangeorderid")),
        placed_at=ist_time(row.get("updatetime"), TIME_FORMATS),
        exchange_at=ist_time(row.get("exchorderupdatetime") or row.get("exchtime"), TIME_FORMATS),
        message=safe_message(row.get("text")),
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("triggerprice")),
        instrument=ref(row),
        side=side_of(row.get("transactiontype")),
        product=ours(OUR_PRODUCT, row.get("producttype")),
        order_type=ours(OUR_ORDER_TYPE, row.get("ordertype")),
        validity=text(row.get("duration")),
        after_market=order_variety == "AMO" if order_variety else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    exchange = text(row.get("exchange"))
    token = text(row.get("symboltoken"))
    segment = SEGMENTS.get((exchange or "").upper())
    return BrokerRef(
        exchange=exchange,
        token=token,
        symbol=text(row.get("tradingsymbol")),
        key=f"{segment}:{token}" if segment and token and token.isdigit() else None,
    )


def optional_int(value: Any) -> int | None:
    return None if value is None else to_int(value)


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    carried_buy, carried_sell = row.get("cfbuyqty"), row.get("cfsellqty")
    overnight = None
    if carried_buy is not None or carried_sell is not None:
        overnight = to_int(carried_buy) - to_int(carried_sell)
    net_avg = row.get("avgnetprice")
    return BrokerPosition(
        instrument=ref(row),
        product=ours(OUR_PRODUCT, row.get("producttype")),
        net_qty=to_int(row.get("netqty")),
        buy_qty=optional_int(row.get("buyqty")),
        sell_qty=optional_int(row.get("sellqty")),
        buy_avg=to_amount(row.get("buyavgprice")),
        sell_avg=to_amount(row.get("sellavgprice")),
        net_avg=to_amount(net_avg if text(net_avg) else row.get("netprice")),
        last_price=to_amount(row.get("ltp")),
        realised_pnl=to_amount(row.get("realised")),
        unrealised_pnl=to_amount(row.get("unrealised")),
        pnl=to_amount(row.get("pnl")),
        overnight_qty=overnight,
    )


def fill_time(value: Any, today: datetime | None = None) -> datetime | None:
    raw = text(value)
    if not raw:
        return None
    full = ist_time(raw, TIME_FORMATS)
    if full:
        return full
    try:
        clock = datetime.strptime(raw, "%H:%M:%S").time()
    except ValueError:
        return None
    day = (today or datetime.now(UTC)).astimezone(IST).date()
    return datetime.combine(day, clock, tzinfo=IST).astimezone(UTC)


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("fillid")),
        broker_order_id=text(row.get("orderid")),
        exchange_order_id=text(row.get("exchangeorderid")),
        quantity=to_int(row.get("fillsize")),
        price=to_price(row.get("fillprice")) or Decimal(0),
        at=fill_time(row.get("filltime")),
    )


def modify_request(spec: OrderSpec, broker_order_id: str) -> dict[str, str]:
    data = request(spec)
    data.pop("ordertag")
    data.pop("squareoff")
    data.pop("stoploss")
    data.pop("transactiontype")
    return {"orderid": broker_order_id, **data}


class AngelOneOrders:
    broker = "angelone"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self._pool = Pool(transport, route, timeout=TIMEOUT, base_url=API)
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
            data, answer = await _answer(
                client,
                "POST",
                "/rest/secure/angelbroking/order/v1/getLtpData",
                credentials,
                session,
                json={"exchange": spec.exchange, "tradingsymbol": spec.symbol, "symboltoken": spec.token},
            )
        price = to_price(data.get("ltp")) if isinstance(data, dict) else None
        if price is None:
            raise BrokerError(
                "Angel One has no last price for this instrument, so a market order can't be priced.",
                reply=answer.reply,
            )
        return price

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client,
                    "POST",
                    "/rest/secure/angelbroking/order/v1/placeOrder",
                    credentials,
                    session,
                    json=request(spec),
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        order_id = text(data.get("orderid") if isinstance(data, dict) else None)
        if not order_id:
            raise UnreadableAnswer(
                "Angel One accepted the order but returned no order ID.", reply=answer.reply
            )
        return Placement(order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            rows = await _call(
                client, "GET", "/rest/secure/angelbroking/order/v1/getOrderBook", credentials, session
            )
        return [normalise(row) for row in rows or [] if isinstance(row, dict) and row.get("orderid")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            rows = await _call(
                client, "GET", "/rest/secure/angelbroking/order/v1/getTradeBook", credentials, session
            )
        return [normalise_trade(row) for row in rows or [] if isinstance(row, dict) and row.get("fillid")]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            rows = await _call(
                client, "GET", "/rest/secure/angelbroking/order/v1/getPosition", credentials, session
            )
        if not isinstance(rows, list):
            return []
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
                "POST",
                "/rest/secure/angelbroking/order/v1/modifyOrder",
                credentials,
                session,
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
                "POST",
                "/rest/secure/angelbroking/order/v1/cancelOrder",
                credentials,
                session,
                json={"variety": variety(spec), "orderid": broker_order_id},
            )
