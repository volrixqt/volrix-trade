from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Mode = Literal["live", "paper"]
Basis = Literal["net", "gross"]


class BuildIn(BaseModel):
    rebuild: bool = False


class CapitalIn(BaseModel):
    strategy_id: int | None = None
    account_id: int | None = None
    mode: Mode = "live"
    currency: str = "INR"
    capital: float | None = Field(default=None, ge=0)


class BrokerageIn(BaseModel):
    method: Literal["order", "lot", "percent"] = "order"
    rate: float = Field(default=20.0, ge=0)
    percent: float = Field(default=0.03, ge=0)


class ManualExitIn(BaseModel):
    exit_price: float = Field(gt=0)
    exit_at: datetime | None = None
    note: str | None = Field(default=None, max_length=200)


class TradeOut(BaseModel):
    id: int
    leg_uid: str
    account_id: int
    account: str | None
    strategy_id: int
    strategy_name: str
    leg_name: str | None
    cycle: int
    mode: str
    broker: str | None
    instrument: str
    exchange: str
    display: str | None
    segment: str | None
    product: str | None
    currency: str
    side: str
    lots: float
    qty: float
    entry_at: datetime
    exit_at: datetime
    entry_date: date
    exit_date: date
    entry_price: float
    exit_price: float
    entry_reference: float | None
    exit_reference: float | None
    gross_pnl: float
    transaction_cost: float
    brokerage: float
    net_pnl: float
    charges: dict[str, Any]
    orders: int
    exit_reason: str | None
    exit_remark: str | None
    recon_status: str
    recon: dict[str, Any]
    native_currency: str
    usd_inr: float | None
