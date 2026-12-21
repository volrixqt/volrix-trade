from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

DayState = Literal["runs", "added", "skipped", "off", "closed", "unknown"]


class StrategyRule(BaseModel):
    id: int
    name: str
    symbol: str
    segment: str
    market: Literal["indices", "stocks", "mcx", "delta"]
    mode: str
    kind: str
    autorun: bool
    runs_once: bool
    autorun_setting: bool
    desired_state: str
    state: str
    rule: str
    trading_days_by: str
    trading_days: list[int]
    editable: bool


class DayEntry(BaseModel):
    strategy_id: int
    state: DayState
    reason: str
    override: str | None = None
    note: str = ""


class MarketDay(BaseModel):
    segment: str
    name: str
    open: bool
    hours: str | None
    titles: list[str]
    source: str


class EventOut(BaseModel):
    kind: str
    family: Literal["holidays", "expiries", "economy", "changes"]
    label: str
    title: str
    detail: str
    importance: str | None = None
    minor: bool = False


class JobOut(BaseModel):
    at: str
    until: str | None = None
    kind: Literal["job", "login", "stream"]
    label: str
    detail: str = ""


class ScheduleDay(BaseModel):
    date: date
    weekday: str
    today: bool
    markets: list[MarketDay]
    events: list[EventOut]
    jobs: list[JobOut]
    entries: list[DayEntry]


class ScheduleOut(BaseModel):
    today: date
    start: date
    strategies: list[StrategyRule]
    days: list[ScheduleDay]


class OverrideIn(BaseModel):
    action: Literal["run", "skip"]
    note: str = Field("", max_length=200)


class BulkIn(BaseModel):
    action: Literal["run", "skip", "clear"]
    strategy_ids: list[int] = Field(default_factory=list, max_length=1000)
    note: str = Field("", max_length=200)


class DayChange(BaseModel):
    day: date
    action: Literal["run", "skip", "clear"]
    note: str = Field("", max_length=200)


class DaysIn(BaseModel):
    changes: list[DayChange] = Field(default_factory=list, max_length=400)


class PreviewDay(BaseModel):
    date: date
    weekday: str
    today: bool
    current: DayEntry
    proposed: DayEntry
    was: DayState
    rule: DayState


class PreviewOut(BaseModel):
    strategy_id: int
    current_rule: str
    rule: str
    trading_days_by: str
    trading_days: list[int]
    days: list[PreviewDay]
