from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, computed_field

from .envelope import broker_said

FundsState = Literal["ok", "logged_out", "expired", "error"]


Shown = Literal["INR", "USD"]


class FundsInrOut(BaseModel):
    rate: Decimal
    available_margin: Decimal | None
    used_margin: Decimal | None
    cash: Decimal | None
    collateral: Decimal | None


class FundsRowOut(BaseModel):
    segment: str
    currency: str
    available_margin: Decimal | None
    used_margin: Decimal | None
    cash: Decimal | None
    collateral: Decimal | None
    inr: FundsInrOut | None = None


class AccountFundsOut(BaseModel):
    account_id: int
    label: str
    broker: str
    broker_name: str
    client_id: str | None
    state: FundsState
    rows: list[FundsRowOut]
    note: str | None
    error: str | None
    failure: dict[str, Any] | None = None
    fetched_at: datetime
    stale: bool = False
    read_at: datetime | None = None

    @computed_field
    @property
    def said(self) -> str | None:
        return broker_said(self.failure, self.error)


class FundsSettingsOut(BaseModel):
    delta_currency: Shown
    usd_inr: Decimal


class FundsSettingsIn(BaseModel):
    delta_currency: Shown
