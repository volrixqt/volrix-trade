from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any, Literal

from fastapi import FastAPI, HTTPException

from brokers import BROKERS, BrokerError
from brokers.shared.base import BrokerUnreachable, RouteError
from core.messaging.messaging import decode
from core.scheduling.autologin import ist_date

from ...config.settings import settings
from ...database import accounts as queries
from ...database.session import ReadSessionLocal, SessionLocal, utcnow
from ..access.crypto import VaultError
from ..updates import post_update
from .accounts_clients import login_lock
from .accounts_login import run_auto_login
from .accounts_schedule import ist_clock, login_schedule
from .accounts_sessions import logged_in_today
from .static_ips import note_route_failure

log = logging.getLogger("volrix.autologin")

ATTEMPTS = 3

Outcome = Literal["ok", "skipped", "failed", "retry", "ignored"]


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, RouteError):
        return exc.transient
    if isinstance(exc, BrokerError):
        return isinstance(exc, BrokerUnreachable) or exc.status >= 500
    return not isinstance(exc, (VaultError, HTTPException))


def describe(exc: BaseException) -> str:
    if isinstance(exc, BrokerError):
        return exc.message
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    if isinstance(exc, VaultError):
        return str(exc)
    return f"Unexpected error ({type(exc).__name__})."


async def login_schedules() -> dict[str, Any]:
    now = utcnow()
    async with ReadSessionLocal() as db:
        accounts = list(await queries.auto_login_accounts(db))
    return {
        "ok": True,
        "today": ist_date(now).isoformat(),
        "accounts": [login_schedule(account, now).to_dict() for account in accounts],
    }


async def _record(
    account_id: int, day: date, status: str, note: str, update: dict[str, Any] | None = None
) -> None:
    async with SessionLocal() as db:
        account = await queries.account_by_id(db, account_id)
        if account is None:
            await db.commit()
            return
        account.auto_login_last_date = day
        account.auto_login_last_at = utcnow()
        account.auto_login_last_status = status
        account.auto_login_last_message = note
        if update:
            await post_update(db, category="login", account_id=account_id, **update)
        await db.commit()


async def scheduled_login(
    app: FastAPI, account_id: int, day: date, *, attempt: int = 1, now: datetime | None = None
) -> Outcome:
    now = now or utcnow()
    async with ReadSessionLocal() as db:
        account = await queries.account_by_id(db, account_id)
    if account is None:
        log.info("Scheduled login for account %s: the account no longer exists", account_id)
        return "ignored"
    if not account.auto_login_enabled:
        log.info("Scheduled login for %s: automatic login is off", account.label)
        return "ignored"
    if day != ist_date(now):
        log.info("Scheduled login for %s on %s arrived on %s; skipped", account.label, day, ist_date(now))
        return "ignored"
    if attempt == 1 and account.auto_login_last_date == day and account.auto_login_last_status == "failed":
        log.info("Scheduled login for %s already failed today; not trying again", account.label)
        return "ignored"

    label = account.label
    broker_name = BROKERS[account.broker].spec.name
    async with login_lock(app, account_id):
        async with ReadSessionLocal() as db:
            account = await queries.account_by_id(db, account_id)
        if account is None:
            return "ignored"
        if logged_in_today(account, now):
            message = f"Already logged in at {ist_clock(account.last_login_at)}; nothing to do."
            await _record(
                account_id,
                day,
                "skipped",
                message,
                {
                    "level": "info",
                    "title": f"{label}: already logged in",
                    "message": f"Scheduled login to {broker_name} skipped. {message}",
                    "dedupe_key": f"login:{account_id}:skipped:{day.isoformat()}",
                    "cooldown": 24 * 3600,
                },
            )
            log.info("Scheduled login for %s skipped: already logged in today", label)
            return "skipped"
        try:
            async with SessionLocal() as db:
                result = await run_auto_login(app, db, account_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = describe(exc)
            if isinstance(exc, RouteError):
                await note_route_failure(exc.route_id, exc.message, account_id)
            if not isinstance(exc, (BrokerError, HTTPException, VaultError)):
                log.exception("Scheduled login for %s failed unexpectedly", label)
            if is_transient(exc) and attempt < ATTEMPTS:
                wait = settings.auto_login_retry_seconds
                note = f"{reason} Trying again in {_duration(wait)} (attempt {attempt} of {ATTEMPTS})."
                await _record(account_id, day, "retrying", note)
                log.warning("Scheduled login for %s failed (%s); retrying", label, reason)
                return "retry"
            tries = f"after {attempt} attempts" if attempt > 1 else "on the first attempt"
            await _record(
                account_id,
                day,
                "failed",
                reason,
                {
                    "level": "error",
                    "title": f"{label}: scheduled login failed",
                    "message": f"{reason} The login to {broker_name} failed {tries}. Log in from the account page.",
                },
            )
            log.warning("Scheduled login for %s failed: %s", label, reason)
            return "failed"
        until = ist_clock(result.session.expires_at)
        retried = f" after {attempt} attempts" if attempt > 1 else ""
        await _record(
            account_id,
            day,
            "ok",
            f"Logged in{retried}. The session lasts until {until}.",
            {
                "level": "info",
                "title": f"{label}: logged in",
                "message": f"Scheduled login to {broker_name} succeeded{retried}. The session lasts until {until}.",
            },
        )
        log.info("Scheduled login for %s succeeded", label)
        return "ok"


def _duration(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        minutes = int(seconds // 60)
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{seconds:g} seconds"


async def handle_job(app: FastAPI, message) -> None:
    payload = decode(message.data)
    try:
        account_id = int(payload["account_id"])
        day = date.fromisoformat(str(payload["date"]))
    except (KeyError, TypeError, ValueError):
        log.error("Dropped a scheduled login job without an account or date: %s", payload)
        await message.ack()
        return
    attempt = max(1, int(message.metadata.num_delivered or 1))
    outcome = await scheduled_login(app, account_id, day, attempt=attempt)
    if outcome == "retry":
        await message.nak(delay=settings.auto_login_retry_seconds)
    else:
        await message.ack()
