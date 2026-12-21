from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

from .calendar import DayOut, SessionIn, SessionOut

Change = Literal["calendar", "close", "open", "hours"]


class SegmentDay(BaseModel):
    segment: str
    name: str
    calendar: DayOut
    now: DayOut
    change: Change
    defaults: list[SessionOut]


class DayChangeOut(BaseModel):
    date: date
    weekday: str
    editable: bool
    reason: str | None
    segments: list[SegmentDay]


class SegmentChangeIn(BaseModel):
    change: Change
    sessions: list[SessionIn] = []


class DayChangeIn(BaseModel):
    segments: dict[str, SegmentChangeIn]
    reason: str = ""
