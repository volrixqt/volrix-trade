from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MAX_MULTIPLIER = 100


class LinkIn(BaseModel):
    account_id: int
    multiplier: int = Field(1, ge=1, le=MAX_MULTIPLIER)
    leverage: str | float | int | None = None
    enabled: bool = True


class LinkPatch(BaseModel):
    multiplier: int | None = Field(None, ge=1, le=MAX_MULTIPLIER)
    leverage: str | float | int | None = None
    enabled: bool | None = None


class EntriesIn(BaseModel):
    paused: bool


BulkAction = Literal["start", "stop", "stop_squareoff", "pause", "resume"]


class BulkIn(BaseModel):
    action: BulkAction
    strategy_ids: list[int] = Field(min_length=1, max_length=200)
    fresh: bool = False


class BulkResult(BaseModel):
    strategy_id: int
    name: str | None
    outcome: Literal["done", "skipped", "failed"]
    message: str


class BulkOut(BaseModel):
    action: BulkAction
    done: int
    skipped: int
    failed: int
    results: list[BulkResult]


class LinkOut(BaseModel):
    account_id: int
    label: str
    broker: str
    broker_name: str
    multiplier: int
    leverage: str | None
    enabled: bool
    logged_in: bool
    open_lots: int


class ControlsOut(BaseModel):
    strategy_id: int
    mode: str
    kind: str
    running: bool
    entries_paused: bool
    delta: bool
    accounts: list[LinkOut]
    note: str
