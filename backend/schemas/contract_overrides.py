from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ContractOverrideIn(BaseModel):
    segment: Literal["NSE_FO", "BSE_FO", "MCX_FO"]
    underlying: str = Field(min_length=1, max_length=64)
    kind: Literal["OPT", "FUT"] | None = None
    expiry: date
    onward: bool = False
    lot_size: int | None = Field(default=None, ge=1, le=10_000_000)
    max_order_qty: int | None = Field(default=None, ge=1, le=1_000_000_000)
    note: str | None = Field(default=None, max_length=200)

    @field_validator("underlying")
    @classmethod
    def _underlying(cls, value: str) -> str:
        name = value.strip().upper()
        if not name:
            raise ValueError("Give an underlying, e.g. NIFTY.")
        return name

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        text = " ".join((value or "").split())
        return text or None

    @model_validator(mode="after")
    def _something(self) -> ContractOverrideIn:
        if self.lot_size is None and self.max_order_qty is None:
            raise ValueError("Set a lot size, a largest order or both.")
        return self


class ContractOverrideOut(BaseModel):
    id: int
    segment: str
    underlying: str
    kind: str | None
    expiry: date
    onward: bool
    lot_size: int | None
    max_order_qty: int | None
    note: str | None
    active: bool
    created_at: datetime
    updated_at: datetime


class ContractOverridesOut(BaseModel):
    date: date
    overrides: list[ContractOverrideOut]
