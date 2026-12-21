from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...config.settings import settings
from ...database import volrix as queries
from ...database.session import engine as write_engine
from ...database.session import read_engine, utcnow
from ...models import Setting, VolrixAccount
from .client import VolrixClient, VolrixError

INSTANCE_KEY = "volrix.instance"
EXPIRY_MARGIN = 60
RECONNECT = "Volrix asks you to connect this account again."


class NeedsReconnect(Exception):
    pass


def client(app: Any) -> VolrixClient:
    found = getattr(app.state, "volrix", None)
    if found is None:
        found = app.state.volrix = VolrixClient(
            settings.volrix_api_url, web_url=settings.volrix_web_url, route_url=settings.volrix_api_internal_url
        )
    return found


def tokens(app: Any) -> dict[int, tuple[str, float]]:
    if not hasattr(app.state, "volrix_tokens"):
        app.state.volrix_tokens = {}
    return app.state.volrix_tokens


def lock(app: Any, account_id: int) -> asyncio.Lock:
    if not hasattr(app.state, "volrix_locks"):
        app.state.volrix_locks = {}
    return app.state.volrix_locks.setdefault(account_id, asyncio.Lock())


async def registration(app: Any, db: AsyncSession) -> dict[str, Any] | None:
    row = await queries.setting_by_key(db, INSTANCE_KEY)
    if row is None:
        return None
    stored = app.state.vault.decrypt(row.value)
    return stored if stored.get("base") == client(app).base else None


async def save_registration(app: Any, db: AsyncSession, value: dict[str, Any]) -> None:
    sealed = app.state.vault.encrypt(value)
    row = await queries.setting_by_key(db, INSTANCE_KEY)
    if row is None:
        queries.add_setting(db, Setting(key=INSTANCE_KEY, value=sealed, updated_at=utcnow()))
    else:
        row.value, row.updated_at = sealed, utcnow()


def store_tokens(app: Any, account: VolrixAccount, reply: dict[str, Any], now: datetime) -> None:
    account.connection_id = str(reply.get("connection_id") or account.connection_id or "")
    account.credentials = app.state.vault.encrypt({"refresh_token": reply["refresh_token"]})
    lifetime = reply.get("refresh_token_expires_in")
    account.refresh_expires_at = now + timedelta(seconds=int(lifetime)) if lifetime else None


def cache(app: Any, account_id: int, reply: dict[str, Any]) -> None:
    if reply.get("access_token"):
        expires = time.monotonic() + int(reply.get("expires_in") or 3600) - EXPIRY_MARGIN
        tokens(app)[account_id] = (reply["access_token"], expires)


async def _mark_reconnect(db: AsyncSession, account_id: int) -> None:
    row = await queries.account_by_id(db, account_id)
    if row is not None:
        row.last_error = RECONNECT
        await db.commit()


def _cached(app: Any, account_id: int) -> str | None:
    found = tokens(app).get(account_id)
    return found[0] if found and found[1] > time.monotonic() else None


async def access_token(app: Any, db: AsyncSession, account_id: int, fresh: bool = False) -> str:
    if not fresh and (found := _cached(app, account_id)):
        return found
    if db.in_transaction():
        await db.commit()
    bind = write_engine if db.bind is read_engine else db.bind
    return await asyncio.shield(_refresh(app, bind, account_id, fresh))


async def _refresh(app: Any, bind: Any, account_id: int, fresh: bool) -> str:
    async with lock(app, account_id), AsyncSession(bind, expire_on_commit=False) as db:
        if not fresh and (found := _cached(app, account_id)):
            return found
        account = await queries.account_by_id(db, account_id)
        if account is None:
            raise NeedsReconnect(RECONNECT)
        known = await registration(app, db)
        refresh_token = app.state.vault.decrypt(account.credentials).get("refresh_token", "")
        await db.rollback()
        if known is None:
            raise NeedsReconnect(RECONNECT)
        try:
            reply = await client(app).refresh(known, refresh_token)
        except VolrixError as exc:
            if exc.reconnect or exc.unregistered:
                tokens(app).pop(account_id, None)
                await _mark_reconnect(db, account_id)
                raise NeedsReconnect(RECONNECT) from None
            raise
        account = await queries.account_by_id(db, account_id)
        if account is None:
            raise NeedsReconnect(RECONNECT)
        store_tokens(app, account, reply, utcnow())
        account.last_error = None
        await db.commit()
        cache(app, account_id, reply)
        return reply["access_token"]
