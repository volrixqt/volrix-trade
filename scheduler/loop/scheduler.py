from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

from core.messaging.messaging import (
    ACCOUNTS_UPDATED,
    CALENDAR_UPDATED,
    SCHEDULER_STATUS,
    SETTINGS_UPDATED,
    encode,
)
from core.scheduling.market_calendar import IST, Calendar
from core.scheduling.schedules import SCHEDULED_JOBS
from core.system.process import answer, figure

from ..jobs.logins import LoginPlan, LoginRun, catch_up_until
from ..jobs.plan import Plan
from ..jobs.registry import Job, registry
from ..nats.publisher import Publisher
from ..nats.requests import fetch_calendar, fetch_schedules, fetch_times

log = logging.getLogger("volrix.scheduler")

MAX_SLEEP = 30.0
REFRESH_EVERY = 600.0
REFRESH_RETRY = 15.0
SEND_RETRY = 15.0
CALENDAR_WAIT = 300.0

LOGINS = "logins"
CALENDAR = "calendar"
SETTINGS = "settings"
SOURCES = (SETTINGS, CALENDAR, LOGINS)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Scheduler:
    def __init__(self, nc, publish: Publisher, jobs: list[Job] | None = None, now: datetime | None = None):
        self.nc = nc
        self.publish = publish
        now = now or utcnow()
        self.plan = Plan(jobs or registry(), now)
        self.logins = LoginPlan(until=catch_up_until(), calendar_ready=False)
        self.started = time.monotonic()
        self.revision = ""
        self.calendar_loaded_at: datetime | None = None
        self.settings_loaded_at: datetime | None = None
        self.wake = asyncio.Event()
        self.stale = set(SOURCES)
        self.fetched_at = {source: 0.0 for source in SOURCES}
        self.loaded = {source: False for source in SOURCES}
        self.described: list[str] = []

    def mark(self, *sources: str) -> None:
        self.stale.update(sources)
        self.wake.set()

    async def subscribe(self) -> None:
        async def on_accounts(_message) -> None:
            self.mark(LOGINS)

        async def on_calendar(_message) -> None:
            self.mark(CALENDAR)

        async def on_settings(_message) -> None:
            self.mark(SETTINGS)

        async def on_status(message) -> None:
            await message.respond(encode(self.status()))

        await self.nc.subscribe(ACCOUNTS_UPDATED, cb=on_accounts)
        await self.nc.subscribe(CALENDAR_UPDATED, cb=on_calendar)
        await self.nc.subscribe(SETTINGS_UPDATED, cb=on_settings)
        await self.nc.subscribe(SCHEDULER_STATUS, cb=on_status)
        await answer(self.nc, "scheduler", lambda: [figure("next", self.next_job(utcnow()))])

    def apply_times(self, times: dict, now: datetime) -> list[Job]:
        jobs = registry(times)
        changed = self.plan.update(jobs, now)
        self.loaded[SETTINGS] = True
        self.settings_loaded_at = now
        for job in changed:
            log.info(
                "%s: now at %s IST, next at %s",
                job.name,
                job.at.strftime("%H:%M"),
                self.plan.next_at[job.name].isoformat(timespec="minutes"),
            )
        return changed

    def apply_calendar(self, calendar: Calendar, revision: str, now: datetime) -> list[LoginRun]:
        changed = revision != self.revision
        catch_up = self.logins.set_calendar(calendar, now)
        self.revision = revision
        self.loaded[CALENDAR] = True
        self.calendar_loaded_at = now
        if changed:
            log.info(
                "Market calendar loaded (revision %s, %d events, %d overrides, %s to %s)",
                revision,
                len(calendar.events),
                len(calendar.overrides),
                calendar.start,
                calendar.end,
            )
        return catch_up

    async def refresh(self) -> None:
        now_mono = time.monotonic()
        for source in SOURCES:
            every = REFRESH_EVERY if self.loaded[source] else REFRESH_RETRY
            if source in self.stale or now_mono - self.fetched_at[source] >= every:
                self.stale.discard(source)
                self.fetched_at[source] = now_mono
                await self._refresh(source)

    async def _refresh(self, source: str) -> None:
        if source == SETTINGS:
            times = await fetch_times(self.nc)
            if times is not None:
                self.apply_times(times, utcnow())
            return
        if source == CALENDAR:
            fetched = await fetch_calendar(self.nc)
            if fetched is not None:
                catch_up = self.apply_calendar(*fetched, utcnow())
                self.describe()
                await self.send_logins(catch_up)
            return
        schedules = await fetch_schedules(self.nc)
        if schedules is None:
            return
        catch_up = self.logins.load(schedules, utcnow())
        self.loaded[LOGINS] = True
        self.describe()
        await self.send_logins(catch_up)

    async def _send_job(self, job: Job, at: datetime, reason: str) -> None:
        try:
            ok = await self.publish(job, at, reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Publishing %s failed", job.name)
            ok = False
        if not ok:
            self.plan.failed(job, at, reason)

    async def _send_login(self, run: LoginRun) -> None:
        try:
            ok = await self.publish.login(run)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Publishing the login of account %s failed", run.schedule.account_id)
            ok = False
        if ok:
            self.logins.sent(run)
        else:
            self.logins.failed(run)

    async def send_logins(self, runs: list[LoginRun]) -> None:
        if runs:
            await asyncio.gather(*(self._send_login(run) for run in runs))

    async def send_jobs(self, runs: list[tuple[Job, datetime, str]]) -> None:
        if runs:
            await asyncio.gather(*(self._send_job(job, at, reason) for job, at, reason in runs))

    async def startup(self, now: datetime) -> None:
        await self.send_jobs([(job, now, "startup") for job in self.plan.jobs if job.on_start])

    def _calendar_overdue(self) -> list[LoginRun]:
        if self.logins.calendar_ready or time.monotonic() - self.started < CALENDAR_WAIT:
            return []
        log.warning(
            "No market calendar from the backend after %d s; catching up logins on the default calendar",
            int(CALENDAR_WAIT),
        )
        self.logins.calendar_ready = True
        return self.logins.catch_up(utcnow())

    def describe(self) -> None:
        if not self.logins.loaded:
            return
        description = self.logins.describe(utcnow())
        if description != self.described:
            self.described = description
            log.info("Loaded %d automatic login schedule(s)", len(description))
            for line in description:
                log.info(line)

    async def tick(self) -> float:
        now = utcnow()
        jobs = self.plan.retries(now) + [(job, at, "schedule") for job, at in self.plan.due(now)]
        logins = self._calendar_overdue() + self.logins.due(now)
        await asyncio.gather(self.send_jobs(jobs), self.send_logins(logins))
        now = utcnow()
        waits = [self.plan.seconds_until_next(now), MAX_SLEEP]
        if self.logins.seconds_until_next(now) is not None:
            waits.append(self.logins.seconds_until_next(now))
        if not all(self.loaded.values()):
            waits.append(REFRESH_RETRY)
        if self.plan.retry or self.logins.retry:
            waits.append(SEND_RETRY)
        return max(min(waits), 0.5)

    def next_job(self, now: datetime) -> str | None:
        labels = {job.key: job.label for job in SCHEDULED_JOBS}
        upcoming = [(at, labels.get(name, name)) for name, at in self.plan.next_at.items()]
        upcoming += [(at, "Scheduled login") for at in self.logins.next_at.values()]
        if not upcoming:
            return None
        at, label = min(upcoming, key=lambda item: item[0])
        at = at.astimezone(IST)
        when = f"{at:%H:%M}" if at.date() == now.astimezone(IST).date() else f"{at.day} {at:%b %H:%M}"
        return f"{label} {when}"

    def status(self) -> dict[str, Any]:
        calendar = self.logins.calendar
        return {
            "ok": True,
            "jobs": self.plan.status(),
            "settings_loaded_at": self.settings_loaded_at.isoformat() if self.settings_loaded_at else None,
            "calendar": {
                "revision": self.revision,
                "loaded_at": self.calendar_loaded_at.isoformat() if self.calendar_loaded_at else None,
                "start": calendar.start.isoformat() if calendar.start else None,
                "end": calendar.end.isoformat() if calendar.end else None,
                "events": len(calendar.events),
                "overrides": len(calendar.overrides),
            },
            "logins": self.logins.status(),
        }
