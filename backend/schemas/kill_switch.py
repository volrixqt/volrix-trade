from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Action = Literal["stop", "stop_squareoff"]


class KillIn(BaseModel):
    action: Action = "stop_squareoff"
    account_ids: list[int] = Field(default_factory=list, max_length=500)
    confirm: bool = False


class KillAccount(BaseModel):
    account_id: int
    label: str
    broker: str
    mode: Literal["live", "paper"]
    logged_in: bool
    disabled: bool
    running_strategies: int
    open_legs: int
    selected: bool


class KillStop(BaseModel):
    strategy_id: int
    name: str
    account_ids: list[int]
    square_off: bool


class KillDisable(BaseModel):
    strategy_id: int
    name: str
    account_ids: list[int]
    keeps: list[str]


class KillExit(BaseModel):
    uid: str
    symbol: str
    strategy_id: str
    strategy: str
    account_id: int
    account: str
    lots: float
    by_strategy: bool


class KillFailure(BaseModel):
    what: str
    message: str


class KillResult(BaseModel):
    stopped: int
    disabled: int
    exits_requested: int
    exits_sent: int
    failures: list[KillFailure]


class KillOut(BaseModel):
    action: Action
    every_account: bool
    confirmed: bool
    accounts: list[KillAccount]
    stop: list[KillStop]
    disable: list[KillDisable]
    exits: list[KillExit]
    legs_kept: int
    result: KillResult | None = None
