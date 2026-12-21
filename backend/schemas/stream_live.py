from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ControlIn(BaseModel):
    action: Literal["start", "stop", "auto"]


class MarketDataIn(BaseModel):
    keep_candles: bool | None = None
    tick_days: int | None = None
    open_interest: bool | None = None
    greeks: bool | None = None
    stale_seconds: int | None = None
    stable_seconds: int | None = None
    history: bool | None = None
    history_equity_days: int | None = None
    history_option_days: int | None = None
    history_accounts: list[int] | None = Field(None, max_length=50)
    history_split: bool | None = None
