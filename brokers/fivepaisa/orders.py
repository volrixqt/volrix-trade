from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx

from core.trading.orders import Status

from ..network.http import Pool
from ..network.route import Route
from ..shared.base import BrokerError, Session, UnreadableAnswer, safe_message
from ..shared.capabilities import QUOTES
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    NotAtExchange,
    OrderSpec,
    Placement,
    StatusMap,
    ms_date,
    needs_quote,
    protected_limit,
    quantities,
    side_of,
    text,
    to_amount,
    to_int,
    to_price,
)
from .client import TIMEOUT, _answer, _exchange_id, _payload, _post

STATUS = StatusMap(
    "fivepaisa",
    {
        "Pending": Status.PENDING,
        "Modified": Status.PENDING,
        "Xmitted": Status.PENDING,
        "Waiting in queue": Status.PENDING,
        "AH Placed": Status.PENDING,
        "AH Modified": Status.PENDING,
        "Placed": Status.PENDING,
        "SL Triggered": Status.PENDING,
        "Fully Executed": Status.EXECUTED,
        "Cancelled": Status.CANCELLED,
        "AH Cancelled": Status.CANCELLED,
        "Rejected By 5P": Status.REJECTED,
        "Rejected by Exch": Status.REJECTED,
    },
)


SEGMENTS = {"NC": "NSE_EQ", "ND": "NSE_FO", "BC": "BSE_EQ", "BD": "BSE_FO", "MD": "MCX_FO"}
VALIDITY = {"0": "DAY", "1": "GTD", "2": "GTC", "3": "IOC", "4": "EOS", "5": "VTD", "6": "FOK"}


def exchange_type(spec: OrderSpec) -> str:
    return "C" if spec.segment.endswith("_EQ") else "D"


def request(spec: OrderSpec, client_code: str | None = None) -> dict[str, Any]:
    if spec.order_type in ("MARKET", "SL_M"):
        raise ValueError("5paisa orders must be converted to LIMIT/SL first (prepare)")
    return {
        "Exchange": spec.exchange,
        "ExchangeType": exchange_type(spec),
        "ScripCode": int(spec.token),
        "Price": float(spec.price) if spec.price is not None else 0,
        "StopLossPrice": float(spec.trigger_price) if spec.trigger_price is not None else 0,
        "OrderType": "B" if spec.side == "BUY" else "S",
        "Qty": spec.quantity,
        "DisQty": 0,
        "IsIntraday": spec.product == "INTRADAY",
        "AHPlaced": "Y" if spec.after_market else "N",
        "RemoteOrderID": spec.client_id,
    }


def raw_status(row: dict[str, Any]) -> str | None:
    return text(row.get("OrderStatus")) or text(row.get("Status"))


def map_status(row: dict[str, Any]) -> Status:
    return STATUS(raw_status(row))


def normalise(row: dict[str, Any]) -> BrokerOrder:
    filled = to_int(row.get("TradedQty"))
    quantity = to_int(row.get("Qty"))
    status = map_status(row)
    pending, cancelled = quantities(status, quantity, filled, None)
    return BrokerOrder(
        broker_order_id=str(row.get("BrokerOrderId")),
        client_id=text(row.get("RemoteOrderID")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("AveragePrice")) if filled else None,
        exchange_order_id=_exchange_id(row.get("ExchOrderID")),
        placed_at=ms_date(row.get("BrokerOrderTime")),
        exchange_at=ms_date(row.get("ExchOrderTime")),
        message=safe_message(row.get("Reason")),
        broker_status=raw_status(row),
        price=to_price(row.get("Rate")),
        trigger_price=to_price(row.get("SLTriggerRate")),
        instrument=ref(row),
        side=side_of(row.get("BuySell")),
        product=product_of(row, row.get("DelvIntra")),
        order_type=order_type_of(row),
        validity=validity_of(row.get("OrderValidity")),
        after_market=after_market_of(row),
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    exchange = text(row.get("Exch"))
    token = text(row.get("ScripCode"))
    segment = SEGMENTS.get(f"{exchange or ''}{text(row.get('ExchType')) or ''}".upper())
    return BrokerRef(
        exchange=exchange,
        token=token,
        symbol=text(row.get("ScripName")),
        key=f"{segment}:{token}" if segment and token and token.isdigit() else None,
    )


def product_of(row: dict[str, Any], raw: Any) -> str | None:
    if text(row.get("MtfFlag")) == "Y":
        return "MTF"
    word = text(raw)
    if word == "I":
        return "INTRADAY"
    if word == "D":
        return "DELIVERY" if text(row.get("ExchType")) == "C" else "CARRYFORWARD"
    return word


def order_type_of(row: dict[str, Any]) -> str | None:
    at_market, with_sl = text(row.get("AtMarket")), text(row.get("WithSL"))
    if at_market not in ("Y", "N"):
        return None
    if with_sl == "Y":
        return "SL_M" if at_market == "Y" else "SL"
    return "MARKET" if at_market == "Y" else "LIMIT"


def validity_of(raw: Any) -> str | None:
    word = text(raw)
    return VALIDITY.get(word, word) if word else None


def after_market_of(row: dict[str, Any]) -> bool | None:
    flags = [text(row.get("AHProcess")), text(row.get("AfterHours"))]
    if not any(flags):
        return None
    return "Y" in flags


def optional_int(value: Any) -> int | None:
    return None if value is None else to_int(value)


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    return BrokerPosition(
        instrument=ref(row),
        product=product_of(row, row.get("OrderFor")),
        net_qty=to_int(row.get("NetQty")),
        buy_qty=optional_int(row.get("BuyQty")),
        sell_qty=optional_int(row.get("SellQty")),
        buy_avg=to_amount(row.get("BuyAvgRate")),
        sell_avg=to_amount(row.get("SellAvgRate")),
        last_price=to_amount(row.get("LTP")),
        realised_pnl=to_amount(row.get("BookedPL")),
        unrealised_pnl=to_amount(row.get("MTOM")),
        overnight_qty=optional_int(row.get("BodQty")),
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("ExchangeTradeID")),
        broker_order_id=None,
        exchange_order_id=_exchange_id(row.get("ExchOrderID")),
        quantity=to_int(row.get("Qty")),
        price=to_price(row.get("Rate")) or Decimal(0),
        at=ms_date(row.get("ExchangeTradeTime")),
    )


def modify_request(spec: OrderSpec, exchange_order_id: str) -> dict[str, Any]:
    if spec.order_type in ("MARKET", "SL_M"):
        raise ValueError("5paisa orders must be converted to LIMIT/SL first (prepare)")
    return {
        "ExchOrderID": exchange_order_id,
        "Price": float(spec.price) if spec.price is not None else 0,
        "StopLossPrice": float(spec.trigger_price) if spec.trigger_price is not None else 0,
        "Qty": spec.quantity,
        "DisQty": 0,
    }


class FivePaisaOrders:
    broker = "fivepaisa"
    matches_by_tag = True

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self._pool = Pool(transport, route, timeout=TIMEOUT)
        self.route = route

    def _client(self):
        return self._pool()

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def last_price(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Decimal:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/MarketSnapshot",
                _payload(
                    credentials,
                    {
                        "ClientCode": credentials["client_code"],
                        "Data": [
                            {
                                "Exchange": spec.exchange,
                                "ExchangeType": exchange_type(spec),
                                "ScripCode": spec.token,
                            }
                        ],
                    },
                ),
                session=session,
            )
        rows = body.get("Data") or []
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        price = to_price(row.get("LastTradedPrice") or row.get("LastRate"))
        if price is None:
            raise BrokerError(
                "5paisa has no last price for this instrument, so a market order can't be priced.",
                reply=answer.reply,
            )
        return price

    def prepare_category(self, spec: OrderSpec) -> str | None:
        return QUOTES if needs_quote(spec) else None

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        return await protected_limit(spec, lambda: self.last_price(credentials, session, spec))

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            body, answer = await _answer(
                client, "/V1/PlaceOrderRequest", _payload(credentials, request(spec)), session=session
            )
        if body.get("Status") not in (0, "0"):
            return Placement(
                None, safe_message(body.get("Message")) or "5paisa rejected the order.", answer.reply
            )
        order_id = str(body.get("BrokerOrderID") or "")
        if not order_id or order_id == "0":
            raise UnreadableAnswer("5paisa accepted the order but returned no order ID.", reply=answer.reply)
        return Placement(order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            body = await _post(
                client,
                "/V4/OrderBook",
                _payload(credentials, {"ClientCode": credentials["client_code"]}),
                session=session,
            )
        rows = body.get("OrderBookDetail")
        return [normalise(row) for row in rows or [] if isinstance(row, dict) and row.get("BrokerOrderId")]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            body = await _post(
                client,
                "/V1/TradeBook",
                _payload(credentials, {"ClientCode": credentials["client_code"]}),
                session=session,
            )
        rows = body.get("TradeBookDetail")
        return [
            normalise_trade(row) for row in rows or [] if isinstance(row, dict) and row.get("ExchangeTradeID")
        ]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V3/NetPositionNetWise",
                _payload(credentials, {"ClientCode": credentials["client_code"]}),
                session=session,
            )
        rows = body.get("NetPositionDetail")
        if body.get("Status") not in (0, "0", 1, "1") and not rows:
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa couldn't read the positions.", reply=answer.reply
            )
        return [
            normalise_position(row) for row in rows or [] if isinstance(row, dict) and row.get("ScripCode")
        ]

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        if not exchange_order_id:
            raise NotAtExchange("5paisa can only modify an order once it has reached the exchange.")
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V1/ModifyOrderRequest",
                _payload(credentials, modify_request(spec, exchange_order_id)),
                session=session,
            )
        if body.get("Status") not in (0, "0"):
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa didn't accept the change.", reply=answer.reply
            )

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        if not exchange_order_id:
            raise NotAtExchange("5paisa can only cancel an order once it has reached the exchange.")
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V1/CancelOrderRequest",
                _payload(credentials, {"ExchOrderID": exchange_order_id}),
                session=session,
            )
        if body.get("Status") not in (0, "0"):
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa couldn't cancel the order.", reply=answer.reply
            )
