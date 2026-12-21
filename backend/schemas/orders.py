from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, computed_field, field_validator

from core.trading.orders import ORDER_TYPES, PRODUCTS, SIDES, VALIDITIES

from .envelope import broker_said


class OrderOut(BaseModel):
    intent_id: str
    strategy_id: str | None
    source: str
    account_id: int
    account_label: str | None
    broker: str | None
    instrument: str
    instrument_name: str | None
    broker_symbol: str | None
    segment: str
    expiry: date | None
    lot_size: int | None
    quantity_unit: str
    side: str
    quantity: int
    order_type: str
    product: str
    validity: str
    price: str | None
    trigger_price: str | None
    reference_price: str | None = None
    sent_order_type: str | None = None
    sent_price: str | None = None
    protection: str | None = None
    after_market: bool
    max_child_qty: int | None
    leverage: str | None
    status: str
    final: bool
    filled_qty: int
    pending_qty: int
    average_price: str | None
    broker_status: str | None
    reason: str | None
    error: dict | None = None
    unconfirmed: bool = False
    children_count: int
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def said(self) -> str | None:
        return broker_said(self.error, self.reason)


class TradeOut(BaseModel):
    trade_id: str
    broker_order_id: str | None
    exchange_order_id: str | None
    quantity: int
    broker_quantity: int
    price: str
    at: datetime


class ChildOut(BaseModel):
    client_id: str
    seq: int
    quantity: int
    broker_quantity: int
    order_type: str
    price: str | None
    trigger_price: str | None
    protection: str | None = None
    status: str
    filled_qty: int
    pending_qty: int
    cancelled_qty: int
    average_price: str | None
    broker_order_id: str | None
    exchange_order_id: str | None
    broker_status: str | None
    reason: str | None
    error: dict | None = None
    modifications: int
    placed_at: datetime | None
    exchange_at: datetime | None
    updated_at: datetime
    trades: list[TradeOut] = []

    @computed_field
    @property
    def said(self) -> str | None:
        return broker_said(self.error, self.reason)


class EventOut(BaseModel):
    at: datetime
    client_id: str | None
    kind: str
    status: str | None
    broker_status: str | None
    filled_qty: int | None
    average_price: str | None
    message: str | None


class OrderDetail(OrderOut):
    children: list[ChildOut]
    events: list[EventOut]


QUANTITY_HELP = (
    "F&O, MCX and Delta quantity is in lots (contracts), not units: 1 is one lot, whatever the lot size. "
    "Cash quantity is in shares."
)
CONFIRM_HELP = (
    "Set true only to place a lot-quantity that is an exact multiple of the lot size (65 lots of NIFTY is "
    "4,225 units): without it such an order is refused, since it usually means units were sent as lots."
)


def _one_of(values: tuple[str, ...], help: str) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", "enum": list(values), "description": help})


class OrderCreate(BaseModel):
    account_id: int
    instrument: str = Field(
        description="An instrument key, e.g. NSE_FO:47357 or DELTA_FO:27 (search_instruments, resolve_instrument)."
    )
    side: Annotated[str, _one_of(SIDES, "BUY or SELL.")]
    quantity: int | str = Field(description=QUANTITY_HELP)
    order_type: Annotated[
        str, _one_of(ORDER_TYPES, "MARKET, LIMIT (price), SL (price and trigger_price) or SL_M (trigger_price).")
    ]
    product: Annotated[
        str,
        _one_of(
            PRODUCTS,
            "INTRADAY, DELIVERY (cash), CARRYFORWARD (F&O overnight; the only one on Delta Exchange) or MTF.",
        ),
    ]
    validity: Annotated[str, _one_of(VALIDITIES, "DAY (default) or IOC.")] = "DAY"
    price: str | float | None = None
    trigger_price: str | float | None = None
    after_market: bool = False
    max_child_qty: int | None = None
    leverage: str | float | None = None
    strategy_id: str | int | None = None
    intent_id: str | None = None
    confirm_quantity: bool = Field(False, description=CONFIRM_HELP)

    @field_validator("strategy_id", mode="before")
    @classmethod
    def _strategy_id(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("strategy_id must be a string or integer.")
        if isinstance(value, int):
            return str(value)
        return value


def _hide_quantity(schema: dict[str, Any]) -> None:
    properties = schema.get("properties")
    if isinstance(properties, dict):
        properties.pop("quantity", None)


class OrderModify(BaseModel):
    model_config = ConfigDict(json_schema_extra=_hide_quantity)

    modify_id: str | None = None
    order_type: Annotated[
        str | None,
        WithJsonSchema({"anyOf": [{"type": "string", "enum": list(ORDER_TYPES)}, {"type": "null"}]}),
    ] = None
    price: str | float | None = None
    trigger_price: str | float | None = None
    quantity: Any = None
