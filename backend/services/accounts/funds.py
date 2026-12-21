import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import Request

from brokers import BROKERS, BrokerError, Session, SessionExpired
from brokers.delta.rupees import in_rupees, usd_inr
from brokers.network.route import Route
from brokers.shared.base import RouteError, failure
from brokers.shared.funds import Funds, FundsRow

from ...database import accounts as account_queries
from ...database.session import Db, utcnow, write_session
from ...database.updates import load_setting, save_setting
from ...models import BrokerAccount
from ...schemas.envelope import Envelope, per_account, single
from ...schemas.funds import (
    AccountFundsOut,
    FundsInrOut,
    FundsRowOut,
    FundsSettingsIn,
    FundsSettingsOut,
    FundsState,
)
from ..access.crypto import VaultError
from .accounts import last_funds_key
from .accounts_clients import AppSource, broker_client, vault
from .accounts_sessions import expire_session, get_account, stored_session
from .static_ips import account_route, note_route_failure

log = logging.getLogger("volrix.funds")

TIMEOUT = 25.0

FUNDS_KEY = "funds_display"

STATE_MESSAGES = {"logged_out": "Not logged in.", "expired": "The broker ended the session."}


@dataclass
class _Ask:
    account_id: int
    label: str
    broker: str
    client_id: str | None
    credentials: dict[str, str] | None
    session: Session | None
    error: str | None = None
    route: Route | None = None


async def _ask(request: AppSource, db: Db, account: BrokerAccount) -> _Ask:
    ask = _Ask(account.id, account.label, account.broker, account.broker_client_id, None, None)
    ask.session = stored_session(request, account)
    if ask.session is None:
        return ask
    try:
        ask.credentials = vault(request).decrypt(account.credentials)
        ask.route = await account_route(request, db, account)
    except VaultError as exc:
        ask.error = str(exc)
    return ask


def _row(row: FundsRow) -> FundsRowOut:
    inr = None
    if row.currency == "USD":
        rate = usd_inr()
        inr = FundsInrOut(
            rate=rate,
            available_margin=in_rupees(row.available_margin, rate),
            used_margin=in_rupees(row.used_margin, rate),
            cash=in_rupees(row.cash, rate),
            collateral=in_rupees(row.collateral, rate),
        )
    return FundsRowOut(
        segment=row.segment,
        currency=row.currency,
        available_margin=row.available_margin,
        used_margin=row.used_margin,
        cash=row.cash,
        collateral=row.collateral,
        inr=inr,
    )


def _out(
    ask: _Ask,
    state: FundsState,
    funds: Funds | None = None,
    error: str | None = None,
    failed: dict[str, Any] | None = None,
) -> AccountFundsOut:
    now = utcnow()
    return AccountFundsOut(
        account_id=ask.account_id,
        label=ask.label,
        broker=ask.broker,
        broker_name=BROKERS[ask.broker].spec.name,
        client_id=ask.client_id,
        state=state,
        rows=[_row(row) for row in (funds.rows if funds else ())],
        note=funds.note if funds else None,
        error=error,
        failure=failed,
        fetched_at=now,
        read_at=now if state == "ok" else None,
    )


MONEY_FIELDS = ("available_margin", "used_margin", "cash", "collateral")


def _amount(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _stored(out: AccountFundsOut) -> dict[str, Any]:
    return {
        "rows": [
            {
                "segment": row.segment,
                "currency": row.currency,
                **{name: None if getattr(row, name) is None else str(getattr(row, name)) for name in MONEY_FIELDS},
            }
            for row in out.rows
        ],
        "note": out.note,
        "read_at": out.fetched_at.isoformat(),
    }


def _restored(out: AccountFundsOut, stored: dict[str, Any]) -> AccountFundsOut:
    try:
        rows = [
            FundsRow(
                str(item["segment"]),
                *(_amount(item.get(name)) for name in MONEY_FIELDS),
                currency=str(item.get("currency") or "INR"),
            )
            for item in stored.get("rows") or []
        ]
        read_at = datetime.fromisoformat(str(stored["read_at"]))
    except (KeyError, TypeError, ValueError):
        return out
    if not rows:
        return out
    return out.model_copy(
        update={"rows": [_row(row) for row in rows], "note": stored.get("note"), "stale": True, "read_at": read_at}
    )


async def _remember(db: Db, results: list[AccountFundsOut]) -> list[AccountFundsOut]:
    read = [result for result in results if result.state == "ok" and result.rows]
    if read:
        if db.in_transaction():
            await db.commit()
        async with write_session(db) as writer:
            for result in read:
                await save_setting(writer, last_funds_key(result.account_id), _stored(result))
            await writer.commit()
    out: list[AccountFundsOut] = []
    for result in results:
        if result.state == "error":
            out.append(_restored(result, await load_setting(db, last_funds_key(result.account_id))))
        else:
            out.append(result)
    await db.commit()
    return out


async def _fetch(request: Request, ask: _Ask) -> tuple[AccountFundsOut, str | None]:
    if ask.session is None:
        return _out(ask, "logged_out", failed=failure("session_expired")), None
    if ask.error or ask.credentials is None:
        unreadable = ask.error or "This account's saved login details can't be read."
        return _out(ask, "error", error=unreadable, failed=failure("conflict")), None
    broker = broker_client(request, ask.broker, ask.route)
    try:
        funds = await asyncio.wait_for(broker.funds(ask.credentials, ask.session), TIMEOUT)
    except SessionExpired as exc:
        return _out(ask, "expired", error=exc.message, failed=exc.to_error()), exc.message
    except RouteError as exc:
        await note_route_failure(exc.route_id, exc.message, ask.account_id)
        return _out(ask, "error", error=exc.message, failed=exc.to_error()), None
    except BrokerError as exc:
        return _out(ask, "error", error=exc.message, failed=exc.to_error()), None
    except TimeoutError:
        name = BROKERS[ask.broker].spec.name
        late = f"{name} didn't answer within {TIMEOUT:.0f} seconds. Try again."
        return _out(ask, "error", error=late, failed=failure("unreachable")), None
    except Exception:
        log.exception("Reading the funds of account %s failed", ask.account_id)
        unread = "Volrix couldn't read the funds from the broker's answer."
        return _out(ask, "error", error=unread, failed=failure("invalid_response")), None
    return _out(ask, "ok", funds), None


async def _fetch_all(request: Request, db: Db, asks: list[_Ask]) -> list[AccountFundsOut]:
    await db.commit()
    results = await asyncio.gather(*(_fetch(request, ask) for ask in asks))
    for ask, (_, expired) in zip(asks, results, strict=True):
        if expired is not None:
            await expire_session(request, db, ask.account_id, expired)
    return await _remember(db, [out for out, _ in results])


async def all_funds(request: Request, db: Db) -> Envelope:
    accounts = (await account_queries.accounts_by_creation(db)).all()
    return per_account(
        await _fetch_all(request, db, [await _ask(request, db, account) for account in accounts])
    )


async def account_funds(account_id: int, request: Request, db: Db) -> Envelope:
    account = await get_account(db, account_id)
    item = (await _fetch_all(request, db, [await _ask(request, db, account)]))[0]
    return single(item, item.state, item.error or STATE_MESSAGES.get(item.state), item.failure)


async def _settings(db: Db) -> FundsSettingsOut:
    stored = (await load_setting(db, FUNDS_KEY)).get("delta_currency")
    return FundsSettingsOut(delta_currency=stored if stored in ("INR", "USD") else "INR", usd_inr=usd_inr())


async def funds_settings(db: Db) -> FundsSettingsOut:
    return await _settings(db)


async def update_funds_settings(body: FundsSettingsIn, db: Db) -> FundsSettingsOut:
    await save_setting(db, FUNDS_KEY, {"delta_currency": body.delta_currency})
    await db.commit()
    return await _settings(db)
