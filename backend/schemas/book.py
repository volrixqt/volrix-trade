from datetime import datetime
from typing import Any, Literal

from fastapi import Query
from pydantic import BaseModel, computed_field

from .envelope import broker_said

BookState = Literal["ok", "logged_out", "expired", "error", "unsupported"]
QuantityUnit = Literal["shares", "lots", "broker"]
MaxAge = Query(
    1000, ge=0, le=60_000, description="Reuse a book the engine read this many ms ago; 0 reads afresh."
)


class InstrumentOut(BaseModel):
    key: str
    segment: str
    exchange: str
    token: str
    symbol: str
    display_name: str
    name: str
    instrument_type: str
    expiry: str | None
    strike: str | None
    lot_size: int
    tick_size: str | None


class BrokerInstrumentOut(BaseModel):
    exchange: str | None
    token: str | None
    symbol: str | None


class OrderRowOut(BaseModel):
    order_id: str
    exchange_order_id: str | None
    client_id: str | None
    placed_by_volrix: bool
    intent_id: str | None = None
    instrument: InstrumentOut | None
    broker_instrument: BrokerInstrumentOut
    side: str | None
    product: str | None
    order_type: str | None
    validity: str | None
    after_market: bool | None
    currency: str = "INR"
    quantity_unit: QuantityUnit
    quantity: int
    filled_qty: int
    pending_qty: int
    cancelled_qty: int
    price: str | None
    trigger_price: str | None
    average_price: str | None
    status: Literal["PENDING", "EXECUTED", "CANCELLED", "REJECTED"]
    broker_status: str | None
    message: str | None
    placed_at: str | None
    exchange_at: str | None


class InrFiguresOut(BaseModel):
    rate: str
    buy_avg: str | None
    sell_avg: str | None
    net_avg: str | None
    last_price: str | None
    realised_pnl: str | None
    unrealised_pnl: str | None
    pnl: str | None


class PositionRowOut(BaseModel):
    currency: str = "INR"
    inr: InrFiguresOut | None = None
    instrument: InstrumentOut | None
    broker_instrument: BrokerInstrumentOut
    product: str | None
    quantity_unit: QuantityUnit
    net_qty: int
    buy_qty: int | None
    sell_qty: int | None
    overnight_qty: int | None
    buy_avg: str | None
    sell_avg: str | None
    net_avg: str | None
    last_price: str | None
    realised_pnl: str | None
    unrealised_pnl: str | None
    pnl: str | None


class BookOut(BaseModel):
    account_id: int
    label: str
    broker: str
    broker_name: str
    state: BookState
    error: str | None
    failure: dict[str, Any] | None = None
    fetched_at: datetime | None
    age_ms: int | None

    @computed_field
    @property
    def said(self) -> str | None:
        return broker_said(self.failure, self.error)


class OrderBookOut(BookOut):
    orders: list[OrderRowOut]


class PositionsOut(BookOut):
    positions: list[PositionRowOut]
