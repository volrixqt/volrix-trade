from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from brokers.shared.orders import OrderSpec
from core.trading import leverage as leverage_rules
from core.trading import protection
from core.trading.orders import ChildView, OrderRequest, Rollup, Status, is_final, rollup, unit_name


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


@dataclass
class Child:
    client_id: str
    seq: int
    intent_id: str
    account_id: int
    quantity: int
    broker_quantity: int
    spec: OrderSpec
    status: Status = Status.PENDING
    filled_qty: int = 0
    pending_qty: int = 0
    cancelled_qty: int = 0
    average_price: Decimal | None = None
    broker_order_id: str | None = None
    exchange_order_id: str | None = None
    broker_status: str | None = None
    reason: str | None = None
    error: dict[str, Any] | None = None
    placed_at: datetime | None = None
    exchange_at: datetime | None = None
    updated_at: datetime = field(default_factory=utcnow)
    version: int = 0
    uncertain_since: float | None = None
    unconfirmed_day: date | None = None
    recovering: bool = False
    modifications: int = 0
    expect: tuple[str, Decimal | None, Decimal | None, float] | None = None
    trades: dict[str, int] = field(default_factory=dict)
    trade_checks: int = 0
    sent_at: float | None = None
    looked_up_at: float | None = None
    cancel_refusals: int = 0
    lookup_missed: bool = False
    seen_at: float | None = None
    refused_at: float | None = None
    blind_cancels: int = 0
    cancelling: bool = False

    def view(self) -> ChildView:
        return ChildView(
            self.seq,
            self.quantity,
            self.status,
            self.filled_qty,
            self.average_price,
            self.reason,
            self.broker_status,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "intent_id": self.intent_id,
            "account_id": self.account_id,
            "seq": self.seq,
            "quantity": self.quantity,
            "broker_quantity": self.broker_quantity,
            "order_type": self.spec.order_type,
            "price": money(self.spec.price),
            "trigger_price": money(self.spec.trigger_price),
            "protection": protection.percent_text(self.spec.protection),
            "status": str(self.status),
            "filled_qty": self.filled_qty,
            "pending_qty": self.pending_qty,
            "cancelled_qty": self.cancelled_qty,
            "average_price": money(self.average_price),
            "broker_order_id": self.broker_order_id,
            "exchange_order_id": self.exchange_order_id,
            "broker_status": self.broker_status,
            "reason": self.reason,
            "error": self.error,
            "placed_at": iso(self.placed_at),
            "exchange_at": iso(self.exchange_at),
            "updated_at": iso(self.updated_at),
            "modifications": self.modifications,
            "unconfirmed": self.unconfirmed_day is not None,
            "version": self.version,
        }


@dataclass
class Parent:
    request: OrderRequest
    broker: str | None
    instrument_name: str | None = None
    broker_symbol: str | None = None
    segment: str | None = None
    expiry: date | None = None
    lot_size: int | None = None
    series: str | None = None
    leverage: Decimal | None = None
    multiplier: int = 1
    max_child: int | None = None
    planned: tuple[int, ...] = ()
    template: OrderSpec | None = None
    applied: tuple[OrderRequest, OrderSpec] | None = None
    children: list[Child] = field(default_factory=list)
    sending: bool = False
    stop_reason: str | None = None
    stop_error: dict[str, Any] | None = None
    cancel_requested: bool = False
    queued_modify: tuple[str, dict[str, Any]] | None = None
    state: Rollup | None = None
    version: int = 0
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)
    timing: dict[str, float] = field(default_factory=dict)

    @property
    def intent_id(self) -> str:
        return self.request.intent_id

    @property
    def unit(self) -> str:
        return unit_name(self.segment or self.request.instrument.split(":")[0])

    @property
    def final(self) -> bool:
        return bool(self.state and self.state.final)

    def error(self) -> dict[str, Any] | None:
        if self.stop_error is not None:
            return self.stop_error
        rejected = (c.error for c in self.children if c.error and c.status == Status.REJECTED)
        return next(rejected, None) or next((c.error for c in self.children if c.error), None)

    def compute(self) -> Rollup:
        return rollup(
            self.request.quantity,
            [c.view() for c in self.children],
            sending=self.sending,
            unit=self.unit,
            stop_reason=self.stop_reason,
            cancel_requested=self.cancel_requested,
        )

    def snapshot(self) -> dict[str, Any]:
        state = self.state or self.compute()
        request = self.request
        return {
            "intent_id": request.intent_id,
            "strategy_id": request.strategy_id,
            "source": request.source,
            "account_id": request.account_id,
            "broker": self.broker,
            "instrument": request.instrument,
            "instrument_name": self.instrument_name,
            "broker_symbol": self.broker_symbol,
            "broker_token": self.template.token if self.template else None,
            "broker_exchange": self.template.exchange if self.template else None,
            "segment": self.segment or request.instrument.split(":")[0],
            "expiry": self.expiry.isoformat() if self.expiry else None,
            "lot_size": self.lot_size,
            "quantity_unit": self.unit,
            "multiplier": self.multiplier,
            "side": request.side,
            "quantity": request.quantity,
            "order_type": request.order_type,
            "product": request.product,
            "validity": request.validity,
            "price": money(request.price),
            "trigger_price": money(request.trigger_price),
            "reference_price": money(request.reference_price),
            "sent_order_type": self.template.order_type if self.template else None,
            "sent_price": money(self.template.price) if self.template else None,
            "protection": protection.percent_text(self.template.protection) if self.template else None,
            "after_market": request.after_market,
            "max_child_qty": request.max_child_qty,
            "leverage": leverage_rules.text(self.leverage),
            "max_child": self.max_child,
            "children_planned": len(self.planned),
            "broker_order_ids": [c.broker_order_id for c in self.children if c.broker_order_id],
            "status": str(state.status),
            "final": state.final,
            "filled_qty": state.filled_qty,
            "pending_qty": state.pending_qty,
            "average_price": money(state.average_price),
            "broker_status": state.broker_status,
            "reason": state.reason,
            "error": self.error(),
            "unconfirmed": any(c.unconfirmed_day is not None and not is_final(c.status) for c in self.children),
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "version": self.version,
        }
