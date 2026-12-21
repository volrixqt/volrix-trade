from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.scheduling.market_calendar import hhmm

from .registry import Job

RETRY_FOR = timedelta(days=1)


@dataclass
class Plan:
    jobs: list[Job]
    now: datetime
    next_at: dict[str, datetime] = field(init=False)
    retry: dict[str, tuple[Job, datetime, str]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.next_at = {job.name: job.next_run(self.now) for job in self.jobs}

    def update(self, jobs: list[Job], now: datetime) -> list[Job]:
        old = {job.name: job for job in self.jobs}
        changed, next_at = [], {}
        for job in jobs:
            before = old.get(job.name)
            if (
                before is not None
                and before.at == job.at
                and before.days == job.days
                and job.name in self.next_at
            ):
                next_at[job.name] = self.next_at[job.name]
            else:
                next_at[job.name] = job.next_run(now)
                changed.append(job)
        self.jobs, self.next_at = list(jobs), next_at
        names = {job.name for job in jobs}
        self.retry = {key: item for key, item in self.retry.items() if item[0].name in names}
        return changed

    def status(self) -> list[dict]:
        return [
            {
                "name": job.name,
                "subject": job.subject,
                "time": hhmm(job.at),
                "next_at": self.next_at[job.name].isoformat(timespec="minutes"),
            }
            for job in self.jobs
        ]

    def due(self, now: datetime) -> list[tuple[Job, datetime]]:
        runs = []
        for job in self.jobs:
            at = self.next_at[job.name]
            if at <= now:
                runs.append((job, at))
                self.next_at[job.name] = job.next_run(max(at, now))
        return runs

    def failed(self, job: Job, at: datetime, reason: str) -> None:
        self.retry[job.message(at, reason)[1]] = (job, at, reason)

    def retries(self, now: datetime) -> list[tuple[Job, datetime, str]]:
        runs = [item for item in self.retry.values() if now - item[1] <= RETRY_FOR]
        self.retry = {}
        return runs

    def seconds_until_next(self, now: datetime) -> float:
        return max(0.0, (min(self.next_at.values()) - now).total_seconds())
