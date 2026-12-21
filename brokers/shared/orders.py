from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from core.trading import protection
from core.trading.orders import Status

from .base import IST, BrokerError, BrokerReply, Session

log = logging.getLogger("volrix.brokers")

OPTION_TYPES = protection.OPTION_TYPES
STOP_MARKET_REFUSED = ("BSE_EQ", "BSE_FO")


class NotAtExchange(BrokerError):
    kind = "not_at_exchange"


class NotOpen(BrokerError):
    pass


@dataclass(frozen=True)
class OrderSpec:
    client_id: str
    segment: str
    exchange: str
    symbol: str
    token: str
    side: str
    quantity: int
    order_type: str
    product: str
    validity: str = "DAY"
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    after_market: bool = False
    tick_size: Decimal | None = None
    instrument_type: str | None = None
    reference_price: Decimal | None = None
    protection: Decimal | None = None

    def with_(self, **changes: Any) -> OrderSpec:
        return replace(self, **changes)


@dataclass(frozen=True)
class Placement:
    broker_order_id: str | None
    rejected: str | None = None
    reply: BrokerReply | None = None
    row: BrokerOrder | None = None


@dataclass(frozen=True)
class BrokerRef:
    exchange: str | None = None
    token: str | None = None
    symbol: str | None = None
    key: str | None = None


@dataclass(frozen=True)
class BrokerOrder:
    broker_order_id: str
    client_id: str | None
    status: Status
    quantity: int
    filled_qty: int
    pending_qty: int
    cancelled_qty: int
    average_price: Decimal | None
    exchange_order_id: str | None
    placed_at: datetime | None
    exchange_at: datetime | None
    message: str | None
    broker_status: str | None
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    instrument: BrokerRef | None = None
    side: str | None = None
    product: str | None = None
    order_type: str | None = None
    validity: str | None = None
    after_market: bool | None = None


@dataclass(frozen=True)
class BrokerPosition:
    instrument: BrokerRef
    product: str | None
    net_qty: int
    buy_qty: int | None = None
    sell_qty: int | None = None
    buy_avg: Decimal | None = None
    sell_avg: Decimal | None = None
    net_avg: Decimal | None = None
    last_price: Decimal | None = None
    realised_pnl: Decimal | None = None
    unrealised_pnl: Decimal | None = None
    pnl: Decimal | None = None
    overnight_qty: int | None = None


@dataclass(frozen=True)
class BrokerTrade:
    trade_id: str
    broker_order_id: str | None
    exchange_order_id: str | None
    quantity: int
    price: Decimal
    at: datetime | None


class OrderAdapter(Protocol):
    broker: str

    async def prepare(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> OrderSpec:
        pass

    async def place(self, credentials: dict[str, str], session: Session, spec: OrderSpec) -> Placement: ...

    async def order_book(self, credentials: dict[str, str], session: Session) -> list[BrokerOrder]: ...

    async def trade_book(self, credentials: dict[str, str], session: Session) -> list[BrokerTrade]: ...

    async def positions(self, credentials: dict[str, str], session: Session) -> list[BrokerPosition]: ...

    async def modify(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None:
        pass

    async def cancel(
        self,
        credentials: dict[str, str],
        session: Session,
        spec: OrderSpec,
        broker_order_id: str,
        exchange_order_id: str | None,
    ) -> None: ...

    async def aclose(self) -> None: ...


def protection_required(spec: OrderSpec) -> bool:
    return protection.required(spec.segment)


def market_to_limit(spec: OrderSpec, reference: Decimal) -> OrderSpec:
    percent = protection.market_percent(spec.instrument_type)
    price = protection.band_price(spec.side, reference, percent, spec.tick_size)
    return spec.with_(order_type="LIMIT", price=price, protection=percent)


def stop_market_to_limit(spec: OrderSpec) -> OrderSpec:
    percent = protection.stop_percent(spec.instrument_type)
    trigger = spec.trigger_price or Decimal(0)
    price = protection.band_price(spec.side, trigger, percent, spec.tick_size)
    return spec.with_(order_type="SL", price=price, protection=percent)


def with_market_protection(spec: OrderSpec) -> OrderSpec:
    if not protection_required(spec):
        return spec
    if spec.order_type == "MARKET":
        return spec.with_(protection=protection.market_percent(spec.instrument_type))
    if spec.order_type == "SL_M":
        return spec.with_(protection=protection.stop_percent(spec.instrument_type))
    return spec


def stop_market_refused(spec: OrderSpec) -> bool:
    if spec.segment in STOP_MARKET_REFUSED:
        return True
    return spec.segment == "NSE_FO" and spec.instrument_type in OPTION_TYPES


def exchange_stop(spec: OrderSpec) -> OrderSpec:
    if spec.order_type == "SL_M" and stop_market_refused(spec):
        return stop_market_to_limit(spec)
    return spec


def protected_param(spec: OrderSpec) -> OrderSpec:
    return with_market_protection(exchange_stop(spec))


def needs_quote(spec: OrderSpec) -> bool:
    return spec.order_type == "MARKET" and spec.reference_price is None and protection_required(spec)


async def protected_limit(spec: OrderSpec, quote: Callable[[], Awaitable[Decimal]]) -> OrderSpec:
    if not protection_required(spec):
        return spec
    if spec.order_type == "MARKET":
        return market_to_limit(spec, spec.reference_price or await quote())
    if spec.order_type == "SL_M":
        return stop_market_to_limit(spec)
    return spec


def to_int(value: Any) -> int:
    try:
        return int(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return 0


def to_price(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return price.normalize() if price > 0 else None


def reverse(table: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for ours, theirs in table.items():
        out.setdefault(str(theirs).upper(), ours)
    return out


def ours(table: dict[str, str], raw: Any) -> str | None:
    word = text(raw)
    return table.get(word.upper(), word) if word else None


def side_of(raw: Any) -> str | None:
    word = (text(raw) or "").upper()
    if word in ("B", "BUY", "BUYING", "1"):
        return "BUY"
    if word in ("S", "SELL", "SELLING", "-1"):
        return "SELL"
    return word or None


def to_amount(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def text(value: Any) -> str | None:
    out = str(value).strip() if value is not None else ""
    return out or None


def ist_time(value: Any, formats: tuple[str, ...]) -> datetime | None:
    raw = text(value)
    if not raw:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            continue
    return None


WORKING_PARTS = ("pending", "trigger", "queue", "transit", "modif", "req", "receiv", "xmit")
WORKING_WORDS = frozenset({"open", "new", "placed", "put", "not", "update", "gte"})
CANCELLED_PARTS = ("cancel", "expir", "lapse")
PART_FILLED = ("partial", "unfill")
EXECUTED_PARTS = ("complete", "fill", "traded", "execut")
WORKING_BOOKS = frozenset({"pending", "open"})
FINISHED_BOOKS = frozenset({"completed", "complete", "closed", "executed", "history"})


def status_by_words(key: str, book: str | None = None, filled_all: bool = False) -> Status | None:
    book = (book or "").lower() or None
    if book in WORKING_BOOKS:
        return Status.PENDING
    words = set(re.findall(r"[a-z]+", key))
    if any(part in key for part in WORKING_PARTS) or words & WORKING_WORDS:
        return Status.PENDING
    rejected = "reject" in key
    cancelled = any(part in key for part in CANCELLED_PARTS)
    if rejected and cancelled:
        return Status.PENDING
    if rejected:
        return Status.REJECTED
    if cancelled:
        return Status.CANCELLED
    if any(part in key for part in PART_FILLED):
        return Status.PENDING
    if any(part in key for part in EXECUTED_PARTS):
        return Status.EXECUTED
    if book in FINISHED_BOOKS:
        return Status.EXECUTED if filled_all else Status.CANCELLED
    return None


class StatusMap:
    def __init__(self, broker: str, table: dict[str, Status]):
        self.broker = broker
        self.table = {self.key(raw): status for raw, status in table.items()}
        self.unknown: set[tuple[str, str | None]] = set()

    @staticmethod
    def key(raw: Any) -> str:
        return " ".join(str(raw if raw is not None else "").split()).lower()

    def __call__(self, raw: Any, book: str | None = None, filled_all: bool = False) -> Status:
        key = self.key(raw)
        status = self.table.get(key)
        if status is not None:
            return status
        found = status_by_words(key, book, filled_all)
        if (key, book) not in self.unknown:
            self.unknown.add((key, book))
            where = f" in the {book} list" if book else ""
            if found is None:
                log.warning(
                    "Unknown %s order status %r%s: treated as PENDING; add it to the status map",
                    self.broker,
                    raw,
                    where,
                )
            else:
                log.warning(
                    "Unknown %s order status %r%s: read as %s from its words; add it to the status map",
                    self.broker,
                    raw,
                    where,
                    found.value,
                )
        return found or Status.PENDING


def quantities(status: Status, quantity: int, filled: int, pending: int | None) -> tuple[int, int]:
    if status in (Status.CANCELLED, Status.REJECTED):
        return 0, max(quantity - filled, 0)
    if status == Status.EXECUTED:
        return 0, max(quantity - filled, 0) if filled else 0
    return (max(quantity - filled, 0) if pending is None else pending), 0


def ms_date(value: Any) -> datetime | None:
    raw = text(value)
    if not raw or not raw.startswith("/Date("):
        return None
    digits = raw[6:].split("+")[0].split("-")[0].rstrip(")/")
    try:
        ms = int(digits)
    except ValueError:
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC) - timedelta(hours=5, minutes=30)
