from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import Query
from pydantic import BaseModel

LineStatus = Literal[
    "legs", "missing", "not_ours", "qty", "order", "avg", "pnl", "unit", "history", "carried", "match"
]
PairKind = Literal["match", "differs", "missing", "beyond_book", "not_sent", "not_ours", "tagged"]
CarrySource = Literal["broker", "order_book"]
Holding = Literal["match", "differs", "broker_only", "volrix_only"]

Day = Query(None, alias="date", description="IST trading day; default today.")


class SideOut(BaseModel):
    net_qty: int
    buy_qty: int
    sell_qty: int
    buy_avg: str | None
    sell_avg: str | None


class OursOut(SideOut):
    realised_pnl: str | None


class BrokerPositionOut(BaseModel):
    net_qty: int
    buy_qty: int | None
    sell_qty: int | None
    buy_avg: str | None
    sell_avg: str | None
    net_avg: str | None
    overnight_qty: int | None
    last_price: str | None
    realised_pnl: str | None
    unrealised_pnl: str | None


class CheckOut(BaseModel):
    kind: str
    text: str


class OurOrderOut(BaseModel):
    intent_id: str
    client_id: str
    seq: int
    strategy_id: str | None
    strategy_name: str | None = None
    leg_uid: str | None = None
    leg: str | None = None
    source: str | None
    side: str
    order_type: str | None
    quantity: int
    filled_qty: int
    price: str | None
    average_price: str | None
    status: str
    broker_status: str | None
    broker_order_id: str | None
    exchange_order_id: str | None
    placed_at: str | None
    exchange_at: str | None


class BrokerOrderOut(BaseModel):
    order_id: str
    exchange_order_id: str | None
    client_id: str | None
    placed_by_volrix: bool
    side: str | None
    order_type: str | None
    quantity: int
    filled_qty: int
    price: str | None
    average_price: str | None
    status: str
    broker_status: str | None
    message: str | None
    placed_at: str | None
    exchange_at: str | None


class PairOut(BaseModel):
    kind: PairKind
    problems: list[str]
    ours: OurOrderOut | None
    broker: BrokerOrderOut | None


class LegHoldingOut(BaseModel):
    uid: str
    strategy_id: str
    strategy_name: str | None
    leg: str
    symbol: str | None = None
    product: str | None
    side: str
    lots: int
    entry_avg: str | None


class LineOut(BaseModel):
    key: str
    instrument_key: str | None
    name: str
    product: str | None
    currency: str
    quantity_unit: str
    tick_size: str
    status: LineStatus
    checks: list[CheckOut]
    broker: BrokerPositionOut | None
    broker_today: SideOut
    carried_qty: int | None
    carried_source: CarrySource | None
    ours: OursOut
    legs_qty: int | None
    legs: list[LegHoldingOut] = []
    holding: Holding | None = None
    realised_note: str | None
    orders: list[PairOut]


class ReconcileOut(BaseModel):
    account_id: int
    label: str
    broker: str
    broker_name: str
    state: str
    error: str | None
    fetched_at: datetime | None
    day: date
    positions_compared: bool
    history_from: datetime | None = None
    history_covers_day: bool = True
    problems: int
    counts: dict[str, int]
    lines: list[LineOut]
