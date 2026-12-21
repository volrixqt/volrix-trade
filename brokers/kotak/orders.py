from __future__ import annotations

from decimal import Decimal, InvalidOperation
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
from . import api

PLACE = "quick/order/rule/ms/place"
MODIFY = "quick/order/vr/modify"
CANCEL = "quick/order/cancel"
ORDERS = "quick/user/orders"
TRADES = "quick/user/trades"
POSITIONS = "quick/user/positions"

SEGMENTS = {
    "NSE_EQ": "nse_cm",
    "BSE_EQ": "bse_cm",
    "NSE_FO": "nse_fo",
    "BSE_FO": "bse_fo",
    "MCX_FO": "mcx_fo",
}
ORDER_TYPE = {"MARKET": "MKT", "LIMIT": "L", "SL": "SL", "SL_M": "SL-M"}
PRODUCT = {"INTRADAY": "MIS", "DELIVERY": "CNC", "CARRYFORWARD": "NRML", "MTF": "MTF"}
SIDE = {"BUY": "B", "SELL": "S"}
OUR_ORDER_TYPE = reverse(ORDER_TYPE)
OUR_PRODUCT = reverse(PRODUCT)
OUR_SEGMENT = {code: name for name, code in SEGMENTS.items()}
TIME_FORMATS = ("%d-%b-%Y %H:%M:%S",)
PLACEHOLDERS = {"", "--", "-", "na", "0"}

STATUS = StatusMap(
    "kotak",
    {
        "put order req received": Status.PENDING,
        "validation pending": Status.PENDING,
        "open pending": Status.PENDING,
        "open": Status.PENDING,
        "modified": Status.PENDING,
        "after market order req received": Status.PENDING,
        "modify after market order req received": Status.PENDING,
        "modify validation pending": Status.PENDING,
        "modify pending": Status.PENDING,
        "trigger pending": Status.PENDING,
        "cancel pending": Status.PENDING,
        "not modified": Status.PENDING,
        "not cancelled": Status.PENDING,
        "complete": Status.EXECUTED,
        "traded": Status.EXECUTED,
        "cancelled": Status.CANCELLED,
        "cancelled after market order": Status.CANCELLED,
        "rejected": Status.REJECTED,
    },
)


def segment(spec: OrderSpec) -> str:
    try:
        return SEGMENTS[spec.segment]
    except KeyError:
        raise BrokerError(f"Kotak Neo orders don't cover the {spec.segment} segment.") from None


def priced(spec: OrderSpec) -> bool:
    return spec.order_type in ("LIMIT", "SL")


def triggered(spec: OrderSpec) -> bool:
    return spec.order_type in ("SL", "SL_M")


def request(spec: OrderSpec) -> dict[str, str]:
    return {
        "am": "YES" if spec.after_market else "NO",
        "dq": "0",
        "es": segment(spec),
        "mp": "0",
        "pc": PRODUCT[spec.product],
        "pf": "N",
        "pr": api.decimal_text(spec.price if priced(spec) else None),
        "pt": ORDER_TYPE[spec.order_type],
        "qt": str(spec.quantity),
        "rt": spec.validity,
        "tp": api.decimal_text(spec.trigger_price if triggered(spec) else None),
        "ts": spec.symbol,
        "tt": SIDE[spec.side],
        "ig": spec.client_id,
        "os": api.ORDER_SOURCE,
    }


def modify_request(spec: OrderSpec, broker_order_id: str) -> dict[str, str]:
    return {
        "no": broker_order_id,
        "tk": spec.token,
        "es": segment(spec),
        "ts": spec.symbol,
        "tt": SIDE[spec.side],
        "pc": PRODUCT[spec.product],
        "am": "YES" if spec.after_market else "NO",
        "dq": "0",
        "mp": "0",
        "pr": api.decimal_text(spec.price if priced(spec) else None),
        "pt": ORDER_TYPE[spec.order_type],
        "qt": str(spec.quantity),
        "tp": api.decimal_text(spec.trigger_price if triggered(spec) else None),
        "vd": spec.validity,
        "os": api.ORDER_SOURCE,
    }


def cancel_request(broker_order_id: str, *, after_market: bool, symbol: str | None) -> dict[str, str]:
    data = {"on": broker_order_id, "am": "YES" if after_market else "NO"}
    if after_market and symbol:
        data["ts"] = symbol
    return data


def value(row: dict[str, Any], key: str) -> str | None:
    raw = text(row.get(key))
    return None if raw is None or raw.lower() in PLACEHOLDERS else raw


def reason(row: dict[str, Any]) -> str | None:
    message = value(row, "rejRsn")
    return safe_message(message) if message else None


def normalise(row: dict[str, Any]) -> BrokerOrder:
    quantity = to_int(row.get("qty"))
    filled = to_int(row.get("fldQty"))
    raw = text(row.get("ordSt")) or text(row.get("stat"))
    status = STATUS(raw)
    unfilled = row.get("unFldSz")
    pending, cancelled = quantities(
        status, quantity, filled, to_int(unfilled) if unfilled not in (None, "") else None
    )
    return BrokerOrder(
        broker_order_id=str(row.get("nOrdNo")),
        client_id=value(row, "GuiOrdId"),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("avgPrc")) if filled else None,
        exchange_order_id=value(row, "exOrdId"),
        placed_at=ist_time(row.get("ordDtTm"), TIME_FORMATS),
        exchange_at=ist_time(value(row, "exCfmTm"), TIME_FORMATS),
        message=reason(row),
        broker_status=raw,
        price=to_price(row.get("prc")),
        trigger_price=to_price(row.get("trgPrc")),
        instrument=ref(row),
        side=side_of(row.get("trnsTp")),
        product=our_product(row),
        order_type=ours(OUR_ORDER_TYPE, row.get("prcTp")),
        validity=value(row, "vldt"),
        after_market=after_market(row, raw),
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    exchange = (text(row.get("exSeg")) or "").lower() or None
    token = value(row, "tok")
    segment = OUR_SEGMENT.get(exchange or "")
    return BrokerRef(
        exchange=exchange,
        token=token,
        symbol=value(row, "trdSym"),
        key=f"{segment}:{token}" if segment and token and token.isdigit() else None,
    )


def derivative(row: dict[str, Any]) -> bool:
    return (text(row.get("exSeg")) or "").lower().endswith("_fo")


def our_product(row: dict[str, Any]) -> str | None:
    product = value(row, "prod")
    if product and product.upper() == "NRML" and not derivative(row):
        return product
    return ours(OUR_PRODUCT, product)


def after_market(row: dict[str, Any], status: str | None) -> bool | None:
    if "after market" in (status or "").lower():
        return True
    if "ordGenTp" not in row:
        return None
    return (text(row.get("ordGenTp")) or "").upper() == "AMO"


def rows(body: Any) -> list[dict[str, Any]]:
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict) and text(row.get("nOrdNo"))]


def trade(row: dict[str, Any]) -> BrokerTrade | None:
    trade_id, price = text(row.get("flId")), to_price(row.get("avgPrc"))
    if not trade_id or price is None:
        return None
    day, clock = text(row.get("flDt")), text(row.get("flTm"))
    return BrokerTrade(
        trade_id=trade_id,
        broker_order_id=text(row.get("nOrdNo")),
        exchange_order_id=value(row, "exOrdId"),
        quantity=to_int(row.get("fldQty")),
        price=price,
        at=ist_time(f"{day} {clock}" if day and clock else None, TIME_FORMATS),
    )


def summed(row: dict[str, Any], *keys: str) -> Decimal | None:
    found = [n for n in (to_amount(row.get(key)) for key in keys) if n is not None]
    return sum(found, Decimal(0)) if found else None


def price_factor(row: dict[str, Any]) -> Decimal:
    def term(key: str) -> Decimal:
        found = to_amount(row.get(key))
        return found if found else Decimal(1)

    return term("multiplier") * term("genNum") / term("genDen") * term("prcNum") / term("prcDen")


def decimals(row: dict[str, Any]) -> Decimal:
    places = to_int(row.get("precision"))
    return Decimal(1).scaleb(-(places if 0 < places <= 8 else 2))


def average(amount: Decimal | None, qty: Decimal | None, row: dict[str, Any]) -> Decimal | None:
    if amount is None or not qty:
        return None
    try:
        return (amount / (qty * price_factor(row))).quantize(decimals(row))
    except (InvalidOperation, ZeroDivisionError):
        return None


def optional_int(value: Decimal | None) -> int | None:
    return None if value is None else int(value)


def quote_query(row: dict[str, Any]) -> str | None:
    exchange = (text(row.get("exSeg")) or "").lower()
    token = value(row, "tok")
    return f"{exchange}|{token}" if exchange in OUR_SEGMENT and token and token.isdigit() else None


def normalise_position(row: dict[str, Any], last: Decimal | None = None) -> BrokerPosition:
    buy_today, sell_today = to_amount(row.get("flBuyQty")), to_amount(row.get("flSellQty"))
    buy_carried, sell_carried = to_amount(row.get("cfBuyQty")), to_amount(row.get("cfSellQty"))
    buy_qty = summed(row, "flBuyQty", "cfBuyQty")
    sell_qty = summed(row, "flSellQty", "cfSellQty")
    if buy_qty is None and sell_qty is None:
        net = to_amount(row.get("qty")) or Decimal(0)
    else:
        net = (buy_qty or Decimal(0)) - (sell_qty or Decimal(0))
    carried = bool(buy_carried) or bool(sell_carried)
    buy_amount = summed(row, "buyAmt", "cfBuyAmt")
    sell_amount = summed(row, "sellAmt", "cfSellAmt")
    buy_avg = None if buy_carried else average(buy_amount, buy_today, row)
    sell_avg = None if sell_carried else average(sell_amount, sell_today, row)
    net_avg = buy_avg if net > 0 else sell_avg if net < 0 else Decimal(0)
    realised = unrealised = pnl = None
    if net == 0 and not carried and (buy_qty or sell_qty):
        realised = (sell_amount or Decimal(0)) - (buy_amount or Decimal(0))
        unrealised, pnl = Decimal(0), realised
    elif net and last is not None and not carried:
        pnl = (sell_amount or Decimal(0)) - (buy_amount or Decimal(0)) + net * last * price_factor(row)
    overnight = None
    if buy_carried is not None or sell_carried is not None:
        overnight = int((buy_carried or Decimal(0)) - (sell_carried or Decimal(0)))
    return BrokerPosition(
        instrument=ref(row),
        product=our_product(row),
        net_qty=int(net),
        buy_qty=optional_int(buy_qty),
        sell_qty=optional_int(sell_qty),
        buy_avg=buy_avg,
        sell_avg=sell_avg,
        net_avg=net_avg,
        last_price=last,
        realised_pnl=realised,
        unrealised_pnl=unrealised,
        pnl=pnl,
        overnight_qty=overnight,
    )


class KotakOrders:
    broker = "kotak"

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
            rows = await api.quotes(client, credentials, session, [f"{segment(spec)}|{spec.token}"], "ltp")
        row = next((r for r in rows if text(r.get("exchange_token")) == spec.token), rows[0] if rows else {})
        price = to_price(row.get("ltp"))
        if price is None:
            raise BrokerError(
                "Kotak Neo has no last price for this instrument, so a market order can't be priced."
            )
        return price

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        async with self._client() as client:
            try:
                body, answer = await api.send(
                    client, "POST", PLACE, credentials, session, data=api.jdata(request(spec))
                )
            except (SessionExpired, RateLimited, BrokerUnreachable, RouteError):
                raise
            except BrokerError as exc:
                return Placement(None, exc.message, exc.reply)
        broker_order_id = text(body.get("nOrdNo")) if isinstance(body, dict) else None
        if not broker_order_id:
            raise UnreadableAnswer(
                "Kotak Neo accepted the order but returned no order number.",
                reply=answer.reply,
            )
        return Placement(broker_order_id)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        async with self._client() as client:
            body = await api.listing(client, ORDERS, credentials, session)
        return [normalise(row) for row in rows(body)]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        async with self._client() as client:
            body = await api.listing(client, TRADES, credentials, session)
        data = body.get("data") if isinstance(body, dict) else None
        found = [trade(row) for row in data if isinstance(row, dict)] if isinstance(data, list) else []
        return [item for item in found if item is not None]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        async with self._client() as client:
            body = await api.listing(client, POSITIONS, credentials, session)
            data = body.get("data") if isinstance(body, dict) else None
            found = [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
            prices = await self._open_prices(client, credentials, session, found)
        return [normalise_position(row, prices.get(quote_query(row) or "")) for row in found]

    async def _open_prices(
        self,
        client: httpx.AsyncClient,
        credentials: dict[str, str],
        session: Session,
        found: list[dict[str, Any]],
    ) -> dict[str, Decimal]:
        wanted = sorted(
            {query for row in found if normalise_position(row).net_qty and (query := quote_query(row))}
        )
        if not wanted:
            return {}
        try:
            quoted = await api.quotes(client, credentials, session, wanted, "ltp")
        except BrokerError:
            return {}
        prices: dict[str, Decimal] = {}
        for row in quoted:
            exchange, token = (text(row.get("exchange")) or "").lower(), text(row.get("exchange_token"))
            price = to_price(row.get("ltp"))
            if exchange and token and price:
                prices[f"{exchange}|{token}"] = price
        return prices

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
                "POST",
                MODIFY,
                credentials,
                session,
                data=api.jdata(modify_request(spec, broker_order_id)),
            )

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        body = cancel_request(broker_order_id, after_market=spec.after_market, symbol=spec.symbol)
        async with self._client() as client:
            await api.call(client, "POST", CANCEL, credentials, session, data=api.jdata(body))
