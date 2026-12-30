from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from ..catalog.instruments import Instrument, broker_mapping
from . import leverage as leverage_rules


class Status(StrEnum):
    PENDING = "PENDING"
    EXECUTED = "EXECUTED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


ENGINE_RESTARTED = "engine_restarted"

FINAL = frozenset({Status.EXECUTED, Status.CANCELLED, Status.REJECTED})

SIDES = ("BUY", "SELL")
ORDER_TYPES = ("MARKET", "LIMIT", "SL", "SL_M")
PRODUCTS = ("INTRADAY", "DELIVERY", "CARRYFORWARD", "MTF")
VALIDITIES = ("DAY", "IOC")

CASH_SEGMENTS = frozenset({"NSE_EQ", "BSE_EQ"})
PRICE_SYMBOL = {"DELTA_FO": "$"}
MAX_CHILDREN = 200
INTENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
CLIENT_ID = re.compile(r"[a-z0-9]{1,20}")
PRICE_STEP = Decimal("0.0001")


class OrderInvalid(ValueError):
    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


def is_final(status: str) -> bool:
    return status in FINAL


def unit_name(segment: str) -> str:
    return "shares" if segment in CASH_SEGMENTS else "lots"


def _decimal(value: Any, name: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise OrderInvalid("Enter a number like 301.25.", name) from None
    if not number.is_finite() or number < 0:
        raise OrderInvalid("Enter a positive price.", name)
    return None if number == 0 else number


def _reference(value: Any) -> Decimal | None:
    try:
        return _decimal(value, "reference_price")
    except OrderInvalid:
        return None


def _choice(value: Any, choices: tuple[str, ...], name: str) -> str:
    text = str(value or "").strip().upper()
    if text not in choices:
        raise OrderInvalid(f"Use one of {', '.join(choices)}.", name)
    return text


@dataclass(frozen=True)
class OrderRequest:
    intent_id: str
    account_id: int
    instrument: str
    side: str
    quantity: int
    order_type: str
    product: str
    validity: str = "DAY"
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    after_market: bool = False
    strategy_id: str | None = None
    max_child_qty: int | None = None
    source: str = "strategy"
    created_at: str | None = None
    leverage: Decimal | None = None
    reference_price: Decimal | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OrderRequest:
        intent_id = str(data.get("intent_id") or "").strip()
        if not INTENT_ID.fullmatch(intent_id):
            raise OrderInvalid("intent_id must be 1-64 letters, digits or . _ : -", "intent_id")
        try:
            account_id = int(data.get("account_id"))
        except (TypeError, ValueError):
            raise OrderInvalid("Choose a broker account.", "account_id") from None
        quantity = data.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int | str):
            raise OrderInvalid("Enter a whole number.", "quantity")
        try:
            quantity = int(str(quantity).strip())
        except ValueError:
            raise OrderInvalid("Enter a whole number.", "quantity") from None
        max_child = data.get("max_child_qty")
        if max_child in (None, ""):
            max_child = None
        else:
            try:
                max_child = int(max_child)
            except (TypeError, ValueError):
                raise OrderInvalid("Enter a whole number.", "max_child_qty") from None
            if max_child < 1:
                raise OrderInvalid("Use at least 1.", "max_child_qty")
        strategy = data.get("strategy_id")
        strategy = str(strategy).strip()[:64] or None if strategy else None
        try:
            leverage = leverage_rules.parse(data.get("leverage"))
        except leverage_rules.LeverageInvalid as exc:
            raise OrderInvalid(exc.message, "leverage") from None
        return cls(
            intent_id=intent_id,
            account_id=account_id,
            instrument=str(data.get("instrument") or "").strip().upper(),
            side=_choice(data.get("side"), SIDES, "side"),
            quantity=quantity,
            order_type=_choice(data.get("order_type"), ORDER_TYPES, "order_type"),
            product=_choice(data.get("product"), PRODUCTS, "product"),
            validity=_choice(data.get("validity") or "DAY", VALIDITIES, "validity"),
            price=_decimal(data.get("price"), "price"),
            trigger_price=_decimal(data.get("trigger_price"), "trigger_price"),
            after_market=bool(data.get("after_market")),
            strategy_id=strategy,
            max_child_qty=max_child,
            source="manual" if data.get("source") == "manual" else "strategy",
            created_at=data.get("created_at"),
            leverage=leverage,
            reference_price=_reference(data.get("reference_price")),
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["price"] = None if self.price is None else str(self.price)
        out["trigger_price"] = None if self.trigger_price is None else str(self.trigger_price)
        out["leverage"] = leverage_rules.text(self.leverage)
        out["reference_price"] = None if self.reference_price is None else str(self.reference_price)
        return out


@dataclass(frozen=True)
class Plan:
    request: OrderRequest
    instrument: Instrument
    broker: str
    broker_symbol: str
    broker_token: str
    broker_exchange: str
    multiplier: int
    max_child: int
    children: tuple[int, ...]


def slices(quantity: int, max_child: int) -> tuple[int, ...]:
    full, rest = divmod(quantity, max_child)
    return (max_child,) * full + ((rest,) if rest else ())


def on_tick(value: Decimal, tick: Decimal | None) -> bool:
    return tick is None or tick <= 0 or value % tick == 0


def round_to_tick(value: Decimal, tick: Decimal | None, *, up: bool) -> Decimal:
    step = tick if tick and tick > 0 else Decimal("0.05")
    rounding = ROUND_CEILING if up else ROUND_FLOOR
    return ((value / step).to_integral_value(rounding=rounding) * step).normalize()


def plan(request: OrderRequest, instrument: Instrument | None, broker: str, *, today: date) -> Plan:
    from brokers.shared.capabilities import CAPABILITIES

    caps = CAPABILITIES.get(broker)
    if caps is None:
        raise OrderInvalid(f"Orders through {broker} aren't supported.")
    if instrument is None:
        raise OrderInvalid(f"There is no instrument {request.instrument} in today's list.", "instrument")
    if not instrument.tradable:
        raise OrderInvalid(f"{instrument.display_name} is an index and can't be traded.", "instrument")
    if instrument.expiry is not None and instrument.expiry < today:
        raise OrderInvalid(f"{instrument.display_name} expired on {instrument.expiry}.", "instrument")
    mapped = broker_mapping(instrument, broker)
    if mapped is None:
        raise OrderInvalid(f"{caps.name} doesn't list {instrument.display_name}.", "instrument")
    if mapped.qty_multiplier is None:
        raise OrderInvalid(
            f"{caps.name}'s quantity unit for {instrument.segment} isn't verified yet, so orders are blocked.",
            "instrument",
        )

    cash = instrument.segment in CASH_SEGMENTS
    unit = unit_name(instrument.segment)
    if request.quantity < 1:
        raise OrderInvalid(f"Enter at least 1 {unit[:-1]}.", "quantity")

    kind = request.order_type
    tick = instrument.tick_size
    if kind in ("LIMIT", "SL"):
        if request.price is None:
            raise OrderInvalid("Enter a limit price.", "price")
    elif request.price is not None:
        raise OrderInvalid(f"{kind.replace('_', '-')} orders don't take a limit price.", "price")
    if kind in ("SL", "SL_M"):
        if request.trigger_price is None:
            raise OrderInvalid("Enter a trigger price.", "trigger_price")
    elif request.trigger_price is not None:
        raise OrderInvalid(f"{kind} orders don't take a trigger price.", "trigger_price")
    for name, value in (("price", request.price), ("trigger_price", request.trigger_price)):
        if value is not None and not on_tick(value, tick):
            raise OrderInvalid(
                f"Use a multiple of the tick size, {PRICE_SYMBOL.get(instrument.segment, '₹')}{tick}.", name
            )
    if kind == "SL" and request.price is not None and request.trigger_price is not None:
        if request.side == "BUY" and request.trigger_price > request.price:
            raise OrderInvalid(
                "For a stop-limit buy, the trigger must be at or below the limit price.", "trigger_price"
            )
        if request.side == "SELL" and request.trigger_price < request.price:
            raise OrderInvalid(
                "For a stop-limit sell, the trigger must be at or above the limit price.", "trigger_price"
            )

    if request.product in ("DELIVERY", "MTF") and not cash:
        raise OrderInvalid(
            f"{request.product.title()} is for cash (equity) orders; use CARRYFORWARD for F&O and MCX.",
            "product",
        )
    if request.product == "CARRYFORWARD" and cash:
        raise OrderInvalid("Carry-forward is for F&O and MCX; use DELIVERY for cash.", "product")
    if request.validity == "IOC":
        if request.after_market:
            raise OrderInvalid("After-market orders can't be IOC.", "validity")
        if kind in ("SL", "SL_M"):
            raise OrderInvalid("Stop orders can't be IOC; use DAY.", "validity")

    if request.leverage is not None and not leverage_rules.applies(broker, instrument.series):
        raise OrderInvalid("Leverage can be set on Delta Exchange perpetuals only.", "leverage")

    reason = caps.unsupported(request, instrument)
    if reason:
        raise OrderInvalid(reason[0], reason[1])

    lot = instrument.lot_size if not cash else 1
    max_child = None
    if instrument.max_order_qty:
        max_child = instrument.max_order_qty // max(lot, 1)
        if max_child < 1:
            raise OrderInvalid(f"{instrument.display_name}'s freeze limit is below one lot.", "quantity")
    if request.max_child_qty is not None:
        max_child = min(max_child, request.max_child_qty) if max_child else request.max_child_qty
    max_child = max_child or request.quantity
    children = slices(request.quantity, max_child)
    if len(children) > MAX_CHILDREN:
        raise OrderInvalid(
            f"This would need {len(children)} orders of at most {max_child} {unit}; the limit is {MAX_CHILDREN}.",
            "quantity",
        )
    return Plan(
        request=request,
        instrument=instrument,
        broker=broker,
        broker_symbol=mapped.symbol,
        broker_token=str(mapped.token),
        broker_exchange=mapped.exchange,
        multiplier=mapped.qty_multiplier,
        max_child=max_child,
        children=children,
    )


def client_id(intent_id: str, seq: int) -> str:
    digest = base64.b32encode(hashlib.sha256(intent_id.encode()).digest()).decode().lower()
    return f"vx{digest[:12]}{_base36(seq).rjust(2, '0')}"


def _base36(number: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        number, rest = divmod(number, 36)
        out = digits[rest] + out
        if not number:
            return out


@dataclass
class ChildView:
    seq: int
    quantity: int
    status: str
    filled_qty: int = 0
    average_price: Decimal | None = None
    reason: str | None = None
    broker_status: str | None = None


@dataclass
class Rollup:
    status: Status
    final: bool
    filled_qty: int
    pending_qty: int
    average_price: Decimal | None
    reason: str | None = None
    unsent_qty: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    broker_status: str | None = None


def average(children: list[ChildView]) -> Decimal | None:
    filled = sum(c.filled_qty for c in children if c.average_price is not None)
    if not filled:
        return None
    value = sum(c.filled_qty * c.average_price for c in children if c.average_price is not None)
    return (value / filled).quantize(PRICE_STEP).normalize()


def broker_statuses(children: list[ChildView]) -> str | None:
    seen: list[str] = []
    for c in sorted(children, key=lambda c: c.seq):
        if c.broker_status and c.broker_status not in seen:
            seen.append(c.broker_status)
    return ", ".join(seen)[:64] or None


CANCELLING = "Cancelling…"


def rollup(
    quantity: int,
    children: list[ChildView],
    *,
    sending: bool,
    unit: str = "lots",
    stop_reason: str | None = None,
    cancel_requested: bool = False,
) -> Rollup:
    filled = sum(c.filled_qty for c in children)
    avg = average(children)
    live = [c for c in children if not is_final(c.status)]
    sent = sum(c.quantity for c in children)
    unsent = max(quantity - sent, 0)
    raw = broker_statuses(children)
    counts: dict[str, int] = {}
    for c in children:
        counts[c.status] = counts.get(c.status, 0) + 1

    if live or sending:
        pending = sum(max(c.quantity - c.filled_qty, 0) for c in live) + (unsent if sending else 0)
        reason = CANCELLING if cancel_requested else stop_reason
        return Rollup(Status.PENDING, False, filled, pending, avg, reason, unsent, counts, raw)

    if filled and filled >= quantity:
        return Rollup(Status.EXECUTED, True, filled, 0, avg, None, 0, counts, raw)

    rejected = [c for c in children if c.status == Status.REJECTED]
    if not children:
        status = Status.CANCELLED if cancel_requested and not stop_reason else Status.REJECTED
        reason = stop_reason or (
            "Cancelled before anything was sent." if status == Status.CANCELLED else "Rejected."
        )
        return Rollup(status, True, 0, 0, None, reason, unsent, counts, raw)

    status = Status.REJECTED if rejected else Status.CANCELLED
    noun = unit[:-1] if quantity == 1 and unit.endswith("s") else unit
    parts = [f"Executed {filled} of {quantity} {noun}"]
    rejected_qty = sum(c.quantity - c.filled_qty for c in rejected)
    if rejected_qty:
        why = next((c.reason for c in rejected if c.reason), None)
        parts.append(f"{rejected_qty} rejected" + (f": {why}" if why else ""))
    cancelled = [c for c in children if c.status == Status.CANCELLED]
    cancelled_qty = sum(c.quantity - c.filled_qty for c in cancelled)
    if cancelled_qty:
        why = None if cancel_requested else next((c.reason for c in cancelled if c.reason), None)
        parts.append(f"{cancelled_qty} cancelled" + (f": {why}" if why else ""))
    if unsent:
        why = None if stop_reason and rejected and stop_reason.endswith("was rejected.") else stop_reason
        parts.append(f"{unsent} not sent" + (f": {why}" if why else ""))
    return Rollup(status, True, filled, 0, avg, "; ".join(parts), unsent, counts, raw)


def fill_delta(
    before_qty: int, before_avg: Decimal | None, after_qty: int, after_avg: Decimal | None
) -> tuple[int, Decimal] | None:
    qty = after_qty - before_qty
    if qty <= 0 or after_avg is None:
        return None
    value = after_qty * after_avg - before_qty * (before_avg or Decimal(0))
    return qty, (value / qty).quantize(PRICE_STEP).normalize()
