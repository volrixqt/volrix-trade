from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class JobOut(BaseModel):
    key: str
    label: str
    description: str
    time: str
    default: str
    next_run: datetime | None


class SchedulerOut(BaseModel):
    reachable: bool
    times: dict[str, str]
    in_sync: bool


class SchedulesOut(BaseModel):
    jobs: list[JobOut]
    scheduler: SchedulerOut


class SchedulesIn(BaseModel):
    times: dict[str, str]
