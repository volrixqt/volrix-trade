from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, field_validator

from core.scheduling.market_calendar import ACTIONS, SEGMENTS

REASON_LIMIT = 300


class SessionOut(BaseModel):
    name: str
    start: str
    end: str


class OverrideOut(BaseModel):
    id: int
    date: date
    segments: list[str]
    action: Literal["close", "open", "hours"]
    sessions: list[SessionOut]
    reason: str
    created_by: str
    created_at: datetime | None
    updated_at: datetime | None


class DayOut(BaseModel):
    segment: str
    date: date
    open: bool
    sessions: list[SessionOut]
    pre_open: SessionOut | None
    source: Literal["default", "volrix", "override"]
    titles: list[str]
    notes: list[str]
    specials: list[str]
    override_id: int | None


class AutoLoginDay(BaseModel):
    logins: int
    skipped: int


class CalendarDay(BaseModel):
    date: date
    weekday: str
    today: bool
    segments: dict[str, DayOut]
    auto_login: AutoLoginDay | None


class SegmentOut(BaseModel):
    key: str
    name: str


class SegmentNow(BaseModel):
    segment: str
    open: bool
    session: SessionOut | None
    closes_at: datetime | None
    next_open: datetime | None


class SyncOut(BaseModel):
    running: bool
    last_success_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None
    window_start: date | None
    window_end: date | None
    events: int | None
    mapped: int | None


class CalendarOut(BaseModel):
    today: date
    start: date
    segments: list[SegmentOut]
    days: list[CalendarDay]
    now: list[SegmentNow]
    overrides: list[OverrideOut]
    sync: SyncOut
    mcx_close_today: str


class AutoLoginPlanItem(BaseModel):
    account_id: int
    label: str
    broker: str
    time: str
    runs_today: bool
    action: Literal["login", "skip", "no_run"]
    reason: str
    open_segments: list[str]
    closed_segments: list[str]


class AutoLoginPlan(BaseModel):
    date: date
    accounts: list[AutoLoginPlanItem]


def clean_reason(value: str) -> str:
    value = " ".join(value.split())
    if not value:
        raise ValueError("Enter a reason, for example the exchange circular.")
    if len(value) > REASON_LIMIT:
        raise ValueError(f"Keep the reason under {REASON_LIMIT} characters.")
    return value


class SessionIn(BaseModel):
    start: str
    end: str


class OverrideIn(BaseModel):
    date: date
    segments: list[str]
    action: str
    sessions: list[SessionIn] = []
    reason: str

    @field_validator("segments")
    @classmethod
    def check_segments(cls, value: list[str]) -> list[str]:
        cleaned = [s.strip().upper() for s in value if s and s.strip()]
        unknown = [s for s in cleaned if s not in SEGMENTS]
        if unknown:
            raise ValueError(f"Unknown segment {', '.join(unknown)}.")
        if not cleaned:
            raise ValueError("Choose at least one segment.")
        return [s for s in SEGMENTS if s in cleaned]

    @field_validator("action")
    @classmethod
    def check_action(cls, value: str) -> str:
        if value not in ACTIONS:
            raise ValueError("Choose close, open or hours.")
        return value

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str) -> str:
        return clean_reason(value)


class TradingDayOut(BaseModel):
    date: date
    weekday: str
    source: Literal["default", "volrix", "override"]
    segments: dict[str, DayOut]
    entry: bool
    changed: bool = False
    reason: str | None


class ClosedDayOut(BaseModel):
    date: date
    weekday: str
    reason: str
    specials: list[str]
    changed: bool = False


class TradingDaysOut(BaseModel):
    start: date
    end: date
    segments: list[str]
    days: list[TradingDayOut]
    closed: list[ClosedDayOut]


class DefaultHoursOut(BaseModel):
    date: date
    segments: dict[str, list[SessionOut]]


class TradingDayIn(BaseModel):
    date: date
    segments: dict[str, list[SessionIn]]
    reason: str

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str) -> str:
        return clean_reason(value)


class TemplateOut(BaseModel):
    name: str
    start: str
    end: str | None
    auto_close: bool


class HoursOut(BaseModel):
    segment: str
    name: str
    pre_open: SessionOut | None
    sessions: list[TemplateOut]
    default: dict[str, Any]


class HoursPage(BaseModel):
    segments: list[HoursOut]
    mcx_close_today: str
    us_dst_today: bool


class TemplateIn(BaseModel):
    name: str = "session"
    start: str
    end: str | None = None
    auto_close: bool = False


class SegmentHoursIn(BaseModel):
    pre_open: SessionIn | None = None
    sessions: list[TemplateIn]


class HoursIn(BaseModel):
    segments: dict[str, SegmentHoursIn]
