from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from core.messaging.messaging import PAPER
from core.trading.orders import Status

from ..shared.base import BrokerError, BrokerUnreachable, Session, SessionExpired
from ..shared.orders import (
    BrokerOrder,
    BrokerPosition,
    BrokerRef,
    BrokerTrade,
    OrderSpec,
    Placement,
    StatusMap,
    protected_limit,
    quantities,
    text,
    to_amount,
    to_int,
    to_price,
    with_market_protection,
)
from .exchange import AMO_RECEIVED, CANCELLED, COMPLETE, OPEN, REJECTED, TRIGGER_PENDING

Request = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

STATUS = StatusMap(
    "paper",
    {
        OPEN: Status.PENDING,
        TRIGGER_PENDING: Status.PENDING,
        AMO_RECEIVED: Status.PENDING,
        COMPLETE: Status.EXECUTED,
        CANCELLED: Status.CANCELLED,
        REJECTED: Status.REJECTED,
    },
)


async def no_quote() -> Decimal:
    raise BrokerError("The paper broker has no quote of its own.")


def order_payload(spec: OrderSpec) -> dict[str, Any]:
    return {
        "client_id": spec.client_id,
        "segment": spec.segment,
        "token": spec.token,
        "symbol": spec.symbol,
        "exchange": spec.exchange,
        "side": spec.side,
        "quantity": spec.quantity,
        "order_type": spec.order_type,
        "product": spec.product,
        "validity": spec.validity,
        "price": None if spec.price is None else str(spec.price),
        "trigger_price": None if spec.trigger_price is None else str(spec.trigger_price),
        "after_market": spec.after_market,
    }


def when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def normalise(row: dict[str, Any]) -> BrokerOrder:
    raw = text(row.get("status")) or ""
    status = STATUS(raw)
    quantity = to_int(row.get("quantity"))
    filled = to_int(row.get("filled_qty"))
    pending, cancelled = quantities(status, quantity, filled, None)
    return BrokerOrder(
        broker_order_id=str(row.get("order_id")),
        client_id=text(row.get("client_id")),
        status=status,
        quantity=quantity,
        filled_qty=filled,
        pending_qty=pending,
        cancelled_qty=cancelled,
        average_price=to_price(row.get("average_price")) if filled else None,
        exchange_order_id=None,
        placed_at=when(row.get("placed_at")),
        exchange_at=when(row.get("filled_at")),
        message=text(row.get("message")),
        broker_status=raw,
        price=to_price(row.get("price")),
        trigger_price=to_price(row.get("trigger_price")),
        instrument=ref(row),
        side=text(row.get("side")),
        product=text(row.get("product")),
        order_type=text(row.get("order_type")),
        validity=text(row.get("validity")),
        after_market=row.get("after_market") if isinstance(row.get("after_market"), bool) else None,
    )


def ref(row: dict[str, Any]) -> BrokerRef:
    return BrokerRef(
        exchange=text(row.get("exchange")), symbol=text(row.get("symbol")), key=text(row.get("instrument"))
    )


def normalise_position(row: dict[str, Any]) -> BrokerPosition:
    def count(name: str) -> int | None:
        return None if row.get(name) is None else to_int(row.get(name))

    return BrokerPosition(
        instrument=ref(row),
        product=text(row.get("product")),
        net_qty=to_int(row.get("net_qty")),
        buy_qty=count("buy_qty"),
        sell_qty=count("sell_qty"),
        buy_avg=to_amount(row.get("buy_avg")),
        sell_avg=to_amount(row.get("sell_avg")),
        net_avg=to_amount(row.get("net_avg")),
        last_price=to_amount(row.get("last_price")),
        realised_pnl=to_amount(row.get("realised_pnl")),
        unrealised_pnl=to_amount(row.get("unrealised_pnl")),
        pnl=to_amount(row.get("pnl")),
        overnight_qty=count("overnight_qty"),
    )


def normalise_trade(row: dict[str, Any]) -> BrokerTrade:
    return BrokerTrade(
        trade_id=str(row.get("trade_id")),
        broker_order_id=text(row.get("order_id")),
        exchange_order_id=None,
        quantity=to_int(row.get("quantity")),
        price=to_price(row.get("price")) or Decimal(0),
        at=when(row.get("at")),
    )


class PaperOrders:
    broker = "paper"

    def __init__(self, request: Request | None = None):
        self.request = request

    async def aclose(self) -> None:
        return None

    async def _call(self, op: str, session: Session, **payload: Any) -> dict[str, Any]:
        if self.request is None:
            raise BrokerUnreachable("The paper broker isn't connected.")
        try:
            data = await self.request(PAPER.format(op=op), {"token": session.access_token, **payload})
        except Exception as exc:
            raise BrokerUnreachable(f"The paper broker didn't answer ({type(exc).__name__}).") from None
        if data.get("ok"):
            return data
        message = data.get("error") or "The paper broker refused the request."
        if data.get("kind") == "session":
            raise SessionExpired(message)
        if data.get("kind") == "unavailable":
            raise BrokerUnreachable(message)
        raise BrokerError(message)

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        if spec.order_type == "MARKET" and spec.reference_price is None:
            return with_market_protection(spec)
        return await protected_limit(spec, no_quote)

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement:
        data = await self._call("place", session, order=order_payload(spec))
        order = data.get("order")
        row = normalise(order) if isinstance(order, dict) and not data.get("rejected") else None
        return Placement(str(data["order_id"]), data.get("rejected"), row=row)

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]:
        data = await self._call("orders", session)
        return [normalise(row) for row in data.get("orders") or [] if isinstance(row, dict)]

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]:
        data = await self._call("trades", session)
        return [normalise_trade(row) for row in data.get("trades") or [] if isinstance(row, dict)]

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]:
        data = await self._call("positions", session)
        return [normalise_position(row) for row in data.get("positions") or [] if isinstance(row, dict)]

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        await self._call(
            "modify",
            session,
            order_id=broker_order_id,
            order_type=spec.order_type,
            price=None if spec.price is None else str(spec.price),
            trigger_price=None if spec.trigger_price is None else str(spec.trigger_price),
        )

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        await self._call("cancel", session, order_id=broker_order_id)
