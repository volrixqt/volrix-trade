from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from core.messaging.messaging import (
    CALENDAR_SYNC,
    CANDLES_PERSIST,
    HISTORY_SYNC,
    INSTRUMENTS_REFRESH,
    STREAM_UNIVERSES_REFRESH,
    TRADES_BUILD,
    UPDATES_CLEANUP,
)
from core.scheduling.schedules import (
    CALENDAR_SYNC_JOB,
    CANDLES_PERSIST_JOB,
    DEFAULT_TIMES,
    HISTORY_MCX_JOB,
    HISTORY_NSE_BSE_JOB,
    INSTRUMENTS_REFRESH_JOB,
    SCHEDULED_JOBS,
    STREAM_UNIVERSES_JOB,
    TRADES_MCX_JOB,
    TRADES_NSE_BSE_JOB,
    TRADES_PREOPEN_JOB,
    UPDATES_CLEANUP_JOB,
)

IST = ZoneInfo("Asia/Kolkata")
EVERY_DAY = frozenset(range(7))
WEEKDAYS = frozenset(range(5))


@dataclass(frozen=True)
class Job:
    name: str
    subject: str
    at: time
    days: frozenset[int] = EVERY_DAY
    on_start: bool = False
    description: str = ""
    extra: dict = field(default_factory=dict)

    def next_run(self, after: datetime) -> datetime:
        local = after.astimezone(IST)
        for offset in range(8):
            day = local.date() + timedelta(days=offset)
            if day.weekday() not in self.days:
                continue
            candidate = datetime.combine(day, self.at, IST)
            if candidate > local:
                return candidate
        raise ValueError(f"Job {self.name} has no run days")

    def last_run(self, at: datetime) -> datetime:
        local = at.astimezone(IST)
        for offset in range(8):
            day = local.date() - timedelta(days=offset)
            if day.weekday() not in self.days:
                continue
            candidate = datetime.combine(day, self.at, IST)
            if candidate <= local:
                return candidate
        raise ValueError(f"Job {self.name} has no run days")

    def message(self, run_at: datetime, reason: str) -> tuple[dict, str]:
        local = run_at.astimezone(IST)
        due = local if reason == "schedule" else self.last_run(local)
        payload = {
            "job": self.name,
            "reason": reason,
            "scheduled_for": local.isoformat(timespec="minutes"),
            "due_for": due.date().isoformat(),
            "only_if_stale": reason != "schedule",
            **self.extra,
        }
        return payload, f"{self.name}:{local.date().isoformat()}:{reason}"


def parse_time(value: str, default: time | None) -> time | None:
    try:
        hours, minutes = value.strip().split(":")
        return time(int(hours), int(minutes))
    except (AttributeError, ValueError):
        return default


def _flag(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


SUBJECTS = {
    CALENDAR_SYNC_JOB: CALENDAR_SYNC,
    STREAM_UNIVERSES_JOB: STREAM_UNIVERSES_REFRESH,
    INSTRUMENTS_REFRESH_JOB: INSTRUMENTS_REFRESH,
    UPDATES_CLEANUP_JOB: UPDATES_CLEANUP,
    CANDLES_PERSIST_JOB: CANDLES_PERSIST,
    HISTORY_NSE_BSE_JOB: HISTORY_SYNC,
    HISTORY_MCX_JOB: HISTORY_SYNC,
    TRADES_NSE_BSE_JOB: TRADES_BUILD,
    TRADES_MCX_JOB: TRADES_BUILD,
    TRADES_PREOPEN_JOB: TRADES_BUILD,
}
EXTRA = {
    HISTORY_NSE_BSE_JOB: {"markets": "nse_bse"},
    HISTORY_MCX_JOB: {"markets": "mcx"},
    TRADES_NSE_BSE_JOB: {"markets": "nse_bse"},
    TRADES_MCX_JOB: {"markets": "mcx"},
    TRADES_PREOPEN_JOB: {"markets": "all"},
}


def registry(times: Mapping[str, time] | None = None, env: Mapping[str, str] | None = None) -> list[Job]:
    env = os.environ if env is None else env
    times = {**DEFAULT_TIMES, **(times or {})}
    on_start = _flag(env.get("SCHEDULER_CATCH_UP"))
    return [
        Job(
            name=job.key,
            subject=SUBJECTS[job.key],
            at=times[job.key],
            days=EVERY_DAY,
            on_start=on_start,
            description=job.description,
            extra=dict(EXTRA.get(job.key, {})),
        )
        for job in SCHEDULED_JOBS
    ]


def today_ist(now: datetime) -> date:
    return now.astimezone(IST).date()
