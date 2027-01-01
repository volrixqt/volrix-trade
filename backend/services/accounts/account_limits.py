from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from functools import partial
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.delta.rupees import usd_inr
from core.messaging.messaging import LEGS_RPC
from core.scheduling.market_calendar import IST

from ...database import accounts as queries
from ...database.session import Db, SessionLocal, utcnow
from ...exceptions.errors import FieldErrors
from ...models import BrokerAccount
from ...schemas.accounts import LimitHitOut, LimitsOut, LimitsUpdate
from ..ticker.chains import closes_before
from ..updates import post_update
from .accounts_sessions import get_account
from .delta_currency import delta_currency

log = logging.getLogger("volrix.limits")

LIMITS_SETTING = "limits"
HIT_SETTING = "limit_hit"
FIELDS = ("max_loss", "max_profit")
NAMES = {"max_loss": "max loss", "max_profit": "max target"}
MOVED = "moved"
MOVED_NAMES = {"max_loss": "moved stop", "max_profit": "moved target"}
MOVED_FIELDS = ("today_stop", "today_target")
TODAY = "today"
ENTRY = "entry"
COUNT_FROM = "count_from"
CURRENCY = "currency"
DELTA = "delta"
SIGNS = {"INR": "₹", "USD": "$"}
LEGS_TIMEOUT = 3.0
SYNC_EVERY = 60.0
SYNC_RETRY = 5.0
CLOSES_EVERY = 50.0
MOST = 1e12
ONE_DAY = 24 * 3600
LEGS_DOWN = "The leg handler isn't running, so the limits can't be changed now. Try again in a moment."

_config_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()
_closes_asked: dict[tuple[str, str], float] = {}


def account_limits(account: BrokerAccount) -> dict[str, float]:
    saved = (account.settings or {}).get(LIMITS_SETTING)
    saved = saved if isinstance(saved, dict) else {}
    return {name: float(saved[name]) for name in FIELDS if saved.get(name)}


def count_from(account: BrokerAccount) -> str:
    saved = (account.settings or {}).get(LIMITS_SETTING)
    return ENTRY if isinstance(saved, dict) and saved.get(COUNT_FROM) == ENTRY else TODAY


def _ist_day() -> str:
    return datetime.now(IST).date().isoformat()


def moved_today(account: BrokerAccount) -> dict[str, float]:
    """The P&L levels that replace the limits for today. Yesterday's no longer count."""
    saved = (account.settings or {}).get(LIMITS_SETTING)
    moved = saved.get(MOVED) if isinstance(saved, dict) else None
    if not isinstance(moved, dict) or moved.get("day") != _ist_day():
        return {}
    return {name: float(moved[name]) for name in MOVED_FIELDS if moved.get(name) is not None}


def _moved_row(moved: dict[str, float]) -> dict[str, Any]:
    return {
        "moved_day": _ist_day() if moved else None,
        "moved_stop": moved.get("today_stop"),
        "moved_target": moved.get("today_target"),
    }


def limit_hit(account: BrokerAccount) -> dict[str, Any] | None:
    found = (account.settings or {}).get(HIT_SETTING)
    return found if isinstance(found, dict) and found.get("kind") in NAMES else None


def hit_out(account: BrokerAccount) -> LimitHitOut | None:
    found = limit_hit(account)
    return None if found is None else LimitHitOut.model_validate(found)


def hit_name(hit: dict[str, Any]) -> str:
    return (MOVED_NAMES if hit.get("moved") else NAMES)[hit["kind"]]


def hit_text(hit: dict[str, Any]) -> str:
    what = "Today's P&L" if hit.get(COUNT_FROM) == TODAY else "P&L from entry"
    currency = str(hit.get("currency") or "INR")
    limit = amount(float(hit.get("limit") or 0), currency)
    return f"{what} was {amount(float(hit.get('pnl') or 0), currency)} against a {hit_name(hit)} of {limit}."


def _set(account: BrokerAccount, name: str, value: Any) -> None:
    other = {k: v for k, v in (account.settings or {}).items() if k != name}
    account.settings = {**other, name: value} if value else other or None


def limits_currency(account: BrokerAccount) -> str:
    """The currency the saved limits were entered in, which the leg handler keeps to. Changing the display setting
    never changes a saved limit."""
    if account.broker != DELTA:
        return "INR"
    saved = (account.settings or {}).get(LIMITS_SETTING)
    return "INR" if isinstance(saved, dict) and saved.get(CURRENCY) == "INR" else "USD"


async def shown_currency(db: AsyncSession, account: BrokerAccount) -> str:
    return await delta_currency(db) if account.broker == DELTA else "INR"


def converted(value: float | None, source: str, target: str) -> float | None:
    if value is None or source == target:
        return value
    rate = float(usd_inr())
    return round(value * rate if target == "INR" else value / rate, 2)


def amount(value: float, currency: str) -> str:
    return f"{'-' if value < 0 else ''}{SIGNS.get(currency, '')}{abs(value):,.2f}"


def _row(account: BrokerAccount) -> dict[str, Any]:
    limits = account_limits(account)
    return {
        "account_id": account.id,
        **{name: limits.get(name) for name in FIELDS},
        COUNT_FROM: count_from(account),
        **_moved_row(moved_today(account)),
        "currency": limits_currency(account),
        "usd_inr": float(usd_inr()),
        "halt": limit_hit(account),
    }


async def limit_rows(db: AsyncSession) -> list[dict[str, Any]]:
    rows = await queries.accounts_by_creation(db)
    return [
        _row(account)
        for account in rows
        if account_limits(account) or moved_today(account) or limit_hit(account)
    ]


async def _ask_legs(app: FastAPI, op: str, **fields: Any) -> dict[str, Any] | None:
    messaging = getattr(app.state, "messaging", None)
    if messaging is None:
        return None
    return await messaging.request(LEGS_RPC, {"op": op, "cmd_id": uuid.uuid4().hex, **fields}, wait=LEGS_TIMEOUT)


async def _send_closes(app: FastAPI, reply: dict[str, Any] | None) -> bool:
    """Gives the leg handler the previous closes it lacks for positions held since an earlier day."""
    day = str((reply or {}).get("day") or "")
    now = time.monotonic()
    wanted = [str(key) for key in (reply or {}).get("closes_wanted") or []]
    for asked in [item for item, at in _closes_asked.items() if item[0] != day or now - at >= CLOSES_EVERY]:
        del _closes_asked[asked]
    keys = [key for key in wanted if (day, key) not in _closes_asked]
    if not keys:
        return False
    _closes_asked.update({(day, key): now for key in keys})
    closes = await closes_before(app, getattr(app.state, "redis", None), date.fromisoformat(day), keys)
    if not closes:
        return False
    sent = await _ask_legs(app, "limits_closes", day=day, closes=closes)
    return bool(sent and sent.get("taken"))


async def _status(app: FastAPI, row: dict[str, Any]) -> dict[str, Any] | None:
    fields = {name: value for name, value in row.items() if name != "halt"}
    reply = await _ask_legs(app, "limits_status", **fields)
    if reply is not None and await _send_closes(app, reply):
        reply = await _ask_legs(app, "limits_status", **fields) or reply
    return reply["account"] if reply and reply.get("ok") else None


async def _legs(app: FastAPI, op: str, **fields: Any) -> dict[str, Any]:
    reply = await _ask_legs(app, op, **fields)
    if reply is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, LEGS_DOWN)
    if not reply.get("ok"):
        raise HTTPException(status.HTTP_409_CONFLICT, str(reply.get("error") or "The leg handler refused."))
    return reply["account"]


def _out(account: BrokerAccount, live: dict[str, Any] | None, shown: str) -> LimitsOut:
    saved = partial(converted, source=limits_currency(account), target=shown)
    counting = partial(converted, source=str((live or {}).get("currency") or "INR"), target=shown)
    limits = account_limits(account)
    moved = moved_today(account)
    hit = live.get("halt") if live is not None else limit_hit(account)
    counted = (live or {}).get("counted") or {}
    return LimitsOut(
        account_id=account.id,
        currency=shown,
        max_loss=saved(limits.get("max_loss")),
        max_profit=saved(limits.get("max_profit")),
        count_from=count_from(account),
        today_stop=saved(moved.get("today_stop")),
        today_target=saved(moved.get("today_target")),
        pnl=counting((live or {}).get("pnl")),
        pnl_today=counting(counted.get(TODAY)),
        pnl_entry=counting(counted.get(ENTRY)),
        estimated=(live or {}).get("estimated") or [],
        watching=live is not None,
        hit=None if not hit else LimitHitOut.model_validate(hit),
        closing=bool(live and live.get("closing")),
        not_closed=(live or {}).get("not_closed") or [],
    )


async def read_limits(account_id: int, request: Request, db: Db) -> LimitsOut:
    account = await get_account(db, account_id)
    row = _row(account)
    shown = await shown_currency(db, account)
    await db.commit()
    return _out(account, await _status(request.app, row), shown)


def _clean(body: LimitsUpdate) -> dict[str, float]:
    found: dict[str, float] = {}
    errors: dict[str, str] = {}
    for name in FIELDS:
        value = getattr(body, name)
        if value is None:
            continue
        if not math.isfinite(value) or round(value, 2) <= 0 or value > MOST:
            errors[name] = "Enter an amount above 0, or leave it empty for no limit."
        else:
            found[name] = round(value, 2)
    for name in MOVED_FIELDS:
        value = getattr(body, name)
        if value is not None and not (math.isfinite(value) and abs(value) <= MOST):
            errors[name] = "Enter a P&L, like -5000 or 5000, or leave it empty."
    if errors:
        raise FieldErrors(errors)
    return found


def _moved(body: LimitsUpdate, kept: dict[str, float]) -> dict[str, float]:
    asked = {name: getattr(body, name) if name in body.model_fields_set else kept.get(name) for name in MOVED_FIELDS}
    return {name: round(value, 2) for name, value in asked.items() if value is not None}


async def update_limits(account_id: int, body: LimitsUpdate, request: Request, db: Db) -> LimitsOut:
    wanted = _clean(body)
    async with _config_lock:
        account = await get_account(db, account_id)
        row = _row(account)
        shown = await shown_currency(db, account)
        currency = body.currency or shown
        if currency == "USD" and account.broker != DELTA:
            raise FieldErrors({CURRENCY: "This account's limits are in INR."})
        counted = body.count_from or row[COUNT_FROM]
        kept = {name: converted(value, row[CURRENCY], currency) for name, value in moved_today(account).items()}
        moved = _moved(body, kept)
        await db.commit()
        await _status(request.app, row)
        live = await _legs(
            request.app,
            "limits_set",
            account_id=account_id,
            **{name: wanted.get(name) for name in FIELDS},
            currency=currency,
            usd_inr=row["usd_inr"],
            count_from=counted,
            **_moved_row(moved),
        )
        account = await get_account(db, account_id)
        saved: dict[str, Any] = dict(wanted)
        if counted == ENTRY:
            saved[COUNT_FROM] = ENTRY
        if moved:
            saved[MOVED] = {"day": _ist_day(), **moved}
        if saved and account.broker == DELTA:
            saved[CURRENCY] = currency
        _set(account, LIMITS_SETTING, saved)
        account.updated_at = utcnow()
        await db.commit()
    return _out(account, live, shown)


async def resume_account(account_id: int, request: Request, db: Db) -> LimitsOut:
    async with _config_lock:
        await get_account(db, account_id)
        await db.commit()
        live = await _legs(request.app, "limits_resume", account_id=account_id)
        account = await get_account(db, account_id)
        _set(account, HIT_SETTING, None)
        account.updated_at = utcnow()
        shown = await shown_currency(db, account)
        await db.commit()
    return _out(account, live, shown)


async def sync(app: FastAPI) -> bool:
    """Gives the leg handler the saved limits and records which accounts it has stopped. Strategies keep running:
    the leg handler keeps them out of a stopped account only. Safe to run as often as wanted."""
    async with _config_lock:
        async with SessionLocal() as db:
            rows = await limit_rows(db)
        reply = await _ask_legs(app, "limits_sync", accounts=rows)
        if reply is None or not reply.get("ok"):
            return False
        await _send_closes(app, reply)
        halts = {int(item["account_id"]): item.get("halt") for item in reply.get("accounts") or []}
        async with SessionLocal() as db:
            for account in list(await queries.accounts_by_creation(db)):
                halt = halts.get(account.id)
                if (halt or None) != limit_hit(account):
                    _set(account, HIT_SETTING, halt)
                    account.updated_at = utcnow()
            await db.commit()
    return True


async def _sync_soon(app: FastAPI) -> None:
    async def go() -> None:
        try:
            await sync(app)
        except Exception:
            log.exception("Couldn't apply an account's limit; trying again shortly")

    task = asyncio.create_task(go(), name="account-limits-sync")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def store_limit_event(
    db: AsyncSession, payload: dict[str, Any], app: FastAPI | None
) -> Callable[[], Awaitable[None]] | None:
    halt = payload.get("halt")
    account_id = payload.get("account_id")
    if not isinstance(halt, dict) or halt.get("kind") not in NAMES or not isinstance(account_id, int):
        return None
    account = await queries.account_by_id(db, account_id)
    label = account.label if account is not None else f"Account {account_id}"
    name = hit_name(halt)
    if payload.get("kind") == "hit":
        await post_update(
            db,
            level="critical",
            category="orders",
            title=f"{label} hit its {name}: closing everything",
            message=(
                f"{hit_text(halt)} Its open entries are cancelled, every strategy "
                "position there is exited at market, and no strategy can enter there for the rest of the day. "
                "Each exit is sent once; if one fails, you get another alert and have to close that position yourself. "
                "Your strategies keep running and trade on their other accounts as usual. Orders you placed by "
                "hand aren't touched."
            ),
            account_id=account_id,
            dedupe_key=f"account-limit:{halt.get('ref')}",
            cooldown=ONE_DAY,
        )
    else:
        await post_update(
            db,
            level="info",
            category="orders",
            title=f"{label} can trade again",
            message=f"It was stopped by its {name}. Running strategies can enter there again.",
            account_id=account_id,
            dedupe_key=f"account-limit:{halt.get('ref')}:cleared",
            cooldown=ONE_DAY,
        )
    return partial(_sync_soon, app) if app is not None else None


async def run(app: FastAPI) -> None:
    while True:
        try:
            done = await sync(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't sync the account limits; trying again shortly")
            done = False
        await asyncio.sleep(SYNC_EVERY if done else SYNC_RETRY)
