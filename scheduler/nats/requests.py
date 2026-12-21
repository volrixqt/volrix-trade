from __future__ import annotations

import logging
from typing import Any

from core.messaging.messaging import CALENDAR_SNAPSHOT, LOGIN_SCHEDULES, SCHEDULE_SETTINGS, decode
from core.scheduling.autologin import LoginSchedule
from core.scheduling.market_calendar import Calendar
from core.scheduling.schedules import job_times

log = logging.getLogger("volrix.scheduler")


async def ask(nc, subject: str, what: str) -> dict[str, Any] | None:
    try:
        reply = await nc.request(subject, b"{}", timeout=10)
    except Exception as exc:
        log.warning("Couldn't get the %s from the backend (%s)", what, type(exc).__name__)
        return None
    data = decode(reply.data)
    if not data.get("ok"):
        log.warning("The backend couldn't send the %s: %s", what, data.get("error"))
        return None
    return data


async def fetch_schedules(nc) -> list[LoginSchedule] | None:
    data = await ask(nc, LOGIN_SCHEDULES, "login schedules")
    if data is None:
        return None
    schedules = []
    for item in data.get("accounts") or []:
        try:
            schedules.append(LoginSchedule.from_dict(item))
        except (KeyError, TypeError, ValueError):
            log.warning("Ignored a malformed login schedule: %s", item)
    return schedules


async def fetch_calendar(nc) -> tuple[Calendar, str] | None:
    data = await ask(nc, CALENDAR_SNAPSHOT, "market calendar")
    if data is None or not isinstance(data.get("calendar"), dict):
        return None
    try:
        return Calendar.from_snapshot(data["calendar"]), str(data["calendar"].get("revision") or "")
    except (KeyError, TypeError, ValueError):
        log.warning("Ignored a malformed market calendar snapshot")
        return None


async def fetch_times(nc) -> dict | None:
    data = await ask(nc, SCHEDULE_SETTINGS, "schedule settings")
    if data is None:
        return None
    return job_times(data.get("times") if isinstance(data.get("times"), dict) else {})
