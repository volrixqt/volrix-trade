from __future__ import annotations

from pydantic import BaseModel, Field

MAX_PINS = 100


class EntriesIn(BaseModel):
    paused: bool


class ConfirmIn(BaseModel):
    confirm: bool = False
    stop_strategies: bool = False


class PinsIn(BaseModel):
    account_ids: list[int] = Field(default_factory=list, max_length=MAX_PINS)


class PinsOut(BaseModel):
    account_ids: list[int]
