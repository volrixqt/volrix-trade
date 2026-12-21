from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import SETTINGS_UPDATED
from core.scheduling.market_calendar import hhmm
from core.scheduling.schedules import JOB_KEYS, SCHEDULED_JOBS, job_times, parse_job_time, times_to_dict

from ..database.session import Db, ReadSessionLocal, utcnow
from ..database.updates import load_setting, save_setting
from ..exceptions.errors import FieldErrors
from ..nats.schedules import scheduler_status
from ..schemas.schedules import JobOut, SchedulerOut, SchedulesIn, SchedulesOut
from .updates import post_update

log = logging.getLogger("volrix.schedules")

SCHEDULES_KEY = "schedules"
LABELS = {job.key: job.label for job in SCHEDULED_JOBS}


async def load_times(db: AsyncSession) -> dict[str, str]:
    return times_to_dict(job_times(await load_setting(db, SCHEDULES_KEY)))


async def schedules_reply() -> dict[str, Any]:
    async with ReadSessionLocal() as db:
        times = await load_times(db)
    return {"ok": True, "times": times}


def _moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _running_times(status: dict[str, Any]) -> dict[str, str]:
    return {
        str(item.get("name")): str(item.get("time"))
        for item in status.get("jobs") or []
        if isinstance(item, dict)
    }


async def _wait_for_scheduler(request: Request, times: dict[str, str], attempts: int = 10) -> dict[str, Any]:
    status: dict[str, Any] = {}
    for _ in range(attempts):
        status = await scheduler_status(request) or {}
        running = _running_times(status)
        if not status.get("ok") or all(running.get(key) == value for key, value in times.items()):
            break
        await asyncio.sleep(0.2)
    return status


async def _out(request: Request, times: dict[str, str], status: dict[str, Any] | None = None) -> SchedulesOut:
    status = status if status is not None else await scheduler_status(request) or {}
    reachable = bool(status.get("ok"))
    jobs = {item.get("name"): item for item in status.get("jobs") or [] if isinstance(item, dict)}
    running = {key: str(item.get("time")) for key, item in jobs.items() if key in JOB_KEYS}
    return SchedulesOut(
        jobs=[
            JobOut(
                key=job.key,
                label=job.label,
                description=job.description,
                time=times[job.key],
                default=hhmm(job.default),
                next_run=_moment(jobs.get(job.key, {}).get("next_at")),
            )
            for job in SCHEDULED_JOBS
        ],
        scheduler=SchedulerOut(
            reachable=reachable,
            times=running,
            in_sync=reachable and all(running.get(key) == value for key, value in times.items()),
        ),
    )


async def read_schedules(request: Request, db: Db) -> SchedulesOut:
    times = await load_times(db)
    await db.commit()
    return await _out(request, times)


async def save_schedules(body: SchedulesIn, request: Request, db: Db) -> SchedulesOut:
    times = await load_times(db)
    errors: dict[str, str] = {}
    changed: list[str] = []
    for key, value in body.times.items():
        if key not in JOB_KEYS:
            errors[key] = "Unknown job."
            continue
        try:
            parsed = hhmm(parse_job_time(value))
        except ValueError as exc:
            errors[key] = str(exc)
            continue
        if parsed != times[key]:
            changed.append(f"{LABELS[key]}: {times[key]} → {parsed} IST")
            times[key] = parsed
    if errors:
        raise FieldErrors(errors)
    if changed:
        await save_setting(db, SCHEDULES_KEY, times)
        await post_update(
            db,
            level="info",
            category="system",
            title="Schedule times changed",
            message="\n".join(changed),
        )
    await db.commit()
    if not changed:
        return await _out(request, times)
    await request.app.state.messaging.publish(
        SETTINGS_UPDATED, {"key": SCHEDULES_KEY, "at": utcnow().isoformat()}
    )
    return await _out(request, times, await _wait_for_scheduler(request, times))
