from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException, Request

from brokers import BROKERS, BrokerError

from ...database import accounts_bulk as queries
from ...database.session import Db, write_session
from ...exceptions.errors import Conflict, FieldErrors
from ...models import BrokerAccount
from ...schemas.accounts_bulk import BulkIn, BulkOut, BulkResult
from ..access.crypto import VaultError
from . import accounts, accounts_login, accounts_paper, accounts_sessions

CONCURRENT = frozenset({"login", "check_session"})
CONCURRENCY = 4
UNEXPECTED = "The action failed unexpectedly; the backend log has the details."

log = logging.getLogger("volrix.accounts")


def _skip(action: str, account: BrokerAccount) -> str | None:
    spec = BROKERS[account.broker].spec if account.broker in BROKERS else None
    simulated = bool(spec and spec.simulated)
    active = accounts_sessions.session_active(account)
    disabled = accounts_sessions.account_disabled(account)
    if action == "login":
        if simulated:
            return "Simulated accounts are always logged in."
        if active:
            return "Already logged in."
        if disabled:
            return "Orders are off for this account; enable it first."
        if spec and accounts_sessions.code_login(account) and not account.auto_login_enabled:
            return "Needs a verification code: log in from the account's page."
        if spec and accounts_sessions.redirect_login(account) and not account.auto_login_enabled:
            return "Needs a login on the broker's page (start_broker_login, or Log in on its row)."
        return None
    if action in ("check_session", "logout"):
        if simulated:
            return "Simulated accounts are always logged in."
        return None if active else "Not logged in."
    if action == "disable":
        if accounts_paper.is_paper_account(account):
            return "The Paper account always takes orders."
        return "Orders are already off." if disabled else None
    return None if disabled else "Orders are already on."


async def _one(action: str, account_id: int, force: bool, request: Request, db) -> str:
    if action == "login":
        out = (await accounts_login.auto_login(account_id, request, db)).data
        return (
            "Logged in."
            if out.session.status == "active"
            else (out.last_error or "The broker refused the login.")
        )
    if action == "check_session":
        out = (await accounts_login.check_session(account_id, request, db)).data
        return (
            "The broker accepted the session."
            if out.session.status == "active"
            else (out.last_error or "The session is no longer valid.")
        )
    if action == "logout":
        await accounts_login.logout_broker(account_id, request, db, force)
        return "Logged out."
    if action == "disable":
        await accounts.disable_account(account_id, request, db)
        return "Orders turned off."
    await accounts.enable_account(account_id, request, db)
    return "Orders turned on."


def _unexpected(account_id: int, row: BrokerAccount | None, exc: BaseException) -> BulkResult:
    log.error("Bulk action failed for account %s", account_id, exc_info=exc)
    label = row.label if row is not None else None
    return BulkResult(account_id=account_id, label=label, outcome="failed", message=UNEXPECTED)


def _missing(account_id: int) -> BulkResult:
    return BulkResult(account_id=account_id, label=None, outcome="failed", message="Not found.")


async def _attempt(body: BulkIn, row: BrokerAccount, request: Request, db) -> BulkResult:
    account_id, label = row.id, row.label
    skip = _skip(body.action, row)
    if skip:
        return BulkResult(account_id=account_id, label=label, outcome="skipped", message=skip)
    try:
        message = await _one(body.action, account_id, body.force, request, db)
    except Conflict as exc:
        await db.rollback()
        return BulkResult(
            account_id=account_id,
            label=label,
            outcome="failed",
            message=exc.message,
            needs_force=bool(exc.data.get("force")),
        )
    except HTTPException as exc:
        await db.rollback()
        return BulkResult(account_id=account_id, label=label, outcome="failed", message=str(exc.detail))
    except BrokerError as exc:
        await db.rollback()
        return BulkResult(account_id=account_id, label=label, outcome="failed", message=exc.message)
    except FieldErrors as exc:
        await db.rollback()
        text = "; ".join(f"{key}: {value}" for key, value in exc.fields.items())
        return BulkResult(account_id=account_id, label=label, outcome="failed", message=text)
    except VaultError as exc:
        await db.rollback()
        return BulkResult(account_id=account_id, label=label, outcome="failed", message=str(exc))
    ok = body.action not in CONCURRENT or message in (
        "Logged in.",
        "The broker accepted the session.",
    )
    return BulkResult(account_id=account_id, label=label, outcome="done" if ok else "failed", message=message)


async def _isolated(
    body: BulkIn, account_id: int, request: Request, db, limit: asyncio.Semaphore, known: bool
) -> BulkResult:
    if not known:
        return _missing(account_id)
    async with limit:
        async with write_session(db) as own:
            rows = list(await queries.accounts_by_ids(own, [account_id]))
            await own.commit()
            if not rows:
                return _missing(account_id)
            return await _attempt(body, rows[0], request, own)


async def bulk(body: BulkIn, request: Request, db: Db) -> BulkOut:
    ids = list(dict.fromkeys(body.account_ids))
    rows = {row.id: row for row in await queries.accounts_by_ids(db, ids)}
    await db.commit()
    results: list[BulkResult] = []
    if body.action in CONCURRENT:
        limit = asyncio.Semaphore(CONCURRENCY)
        outcomes = await asyncio.gather(
            *(_isolated(body, account_id, request, db, limit, account_id in rows) for account_id in ids),
            return_exceptions=True,
        )
        for account_id, outcome in zip(ids, outcomes, strict=True):
            if isinstance(outcome, BulkResult):
                results.append(outcome)
            elif isinstance(outcome, Exception):
                results.append(_unexpected(account_id, rows.get(account_id), outcome))
            else:
                raise outcome
    else:
        for account_id in ids:
            row = rows.get(account_id)
            if row is None:
                results.append(_missing(account_id))
                continue
            await db.refresh(row)
            results.append(await _attempt(body, row, request, db))
    counts = {
        outcome: sum(1 for item in results if item.outcome == outcome)
        for outcome in ("done", "skipped", "failed")
    }
    return BulkOut(action=body.action, results=results, **counts)
