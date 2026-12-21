from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Literal

from fastapi import FastAPI, HTTPException

from brokers import BROKERS, BrokerError
from brokers.shared.base import RouteError
from core.scheduling.autologin import ist_date

from ...database import accounts as queries
from ...database.session import ReadSessionLocal, SessionLocal, utcnow
from ...models import BrokerAccount
from ..access.crypto import VaultError
from ..updates import post_update
from .accounts_clients import login_lock
from .accounts_login import run_renewal
from .accounts_schedule import ist_clock
from .accounts_sessions import session_active
from .autologin import describe, is_transient
from .static_ips import note_route_failure

log = logging.getLogger("volrix.renewal")

RENEW_AHEAD = timedelta(minutes=15)
CHECK_EVERY = 60.0

Outcome = Literal["renewed", "skipped", "retry", "failed"]


def renewable(broker: str) -> bool:
    entry = BROKERS.get(broker)
    return entry is not None and hasattr(entry, "renew_session")


def renewal_due(account: BrokerAccount, now: datetime) -> bool:
    return (
        renewable(account.broker)
        and session_active(account, now)
        and account.session_expires_at - now <= RENEW_AHEAD
        and account.last_login_at is not None
        and ist_date(account.last_login_at) == ist_date(now)
    )


class Renewals:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.given_up: dict[int, datetime] = {}

    async def due(self, now: datetime) -> list[int]:
        brokers = [name for name in BROKERS if renewable(name)]
        if not brokers:
            return []
        async with ReadSessionLocal() as db:
            accounts = list(await queries.accounts_expiring(db, brokers, now, now + RENEW_AHEAD))
        return [
            account.id
            for account in accounts
            if renewal_due(account, now) and self.given_up.get(account.id) != account.session_expires_at
        ]

    async def tick(self, now: datetime | None = None) -> dict[int, Outcome]:
        now = now or utcnow()
        return {account_id: await self.renew(account_id, now) for account_id in await self.due(now)}

    async def renew(self, account_id: int, now: datetime) -> Outcome:
        lock = login_lock(self.app, account_id)
        if lock.locked():
            return "skipped"
        async with lock:
            async with SessionLocal() as db:
                account = await queries.account_by_id(db, account_id)
                await db.commit()
                if account is None or not renewal_due(account, now):
                    return "skipped"
                label, ends = account.label, account.session_expires_at
                name = BROKERS[account.broker].spec.name
                try:
                    result = await run_renewal(self.app, db, account_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    reason = describe(exc)
                    if isinstance(exc, RouteError):
                        await note_route_failure(exc.route_id, exc.message, account_id)
                    if not isinstance(exc, (BrokerError, HTTPException, VaultError)):
                        log.exception("Renewing the session of %s failed unexpectedly", label)
                    if is_transient(exc):
                        log.warning("Renewing the session of %s failed (%s); trying again", label, reason)
                        return "retry"
                    return await self._give_up(account_id, label, name, ends, reason)
                self.given_up.pop(account_id, None)
                until = ist_clock(result.session.expires_at)
                await post_update(
                    db,
                    level="info",
                    category="login",
                    title=f"{label}: session renewed",
                    message=f"Renewed the {name} session before it ended. It now lasts until {until}.",
                    account_id=account_id,
                )
                await db.commit()
                log.info("Renewed the session of %s until %s", label, until)
                return "renewed"

    async def _give_up(self, account_id: int, label: str, name: str, ends: datetime, reason: str) -> Outcome:
        self.given_up[account_id] = ends
        async with SessionLocal() as db:
            await post_update(
                db,
                level="warning",
                category="login",
                title=f"{label}: session not renewed",
                message=(
                    f"{reason} Volrix couldn't renew the {name} session, which ends at {ist_clock(ends)}. "
                    "Log in again from the account page."
                ),
                account_id=account_id,
                dedupe_key=f"login:{account_id}:renewal",
                cooldown=3600,
            )
            await db.commit()
        log.warning("Renewing the session of %s failed: %s", label, reason)
        return "failed"


async def run(app: FastAPI, every: float = CHECK_EVERY) -> None:
    renewals = Renewals(app)
    while True:
        try:
            await renewals.tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Checking sessions to renew failed")
        await asyncio.sleep(every)
