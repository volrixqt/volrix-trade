from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from fastapi import FastAPI

from brokers import BROKERS
from core.trading.orders import CANCELLING

from ...database import accounts as account_queries
from ...database import orders as queries
from ...database.session import ReadSessionLocal, utcnow
from ..access.crypto import VaultError
from ..accounts.static_ips import route_of
from .orders import today_ist
from .orders_events import CHILD_FIELDS, PARENT_FIELDS


async def account_access(app: FastAPI, data: dict[str, Any]) -> dict[str, Any]:
    try:
        account_id = int(data.get("account_id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "No account given.", "kind": "invalid_request"}
    async with ReadSessionLocal() as db:
        account = await queries.account_by_id(db, account_id)
        static_ip = (
            await queries.static_ip_by_id(db, account.static_ip_id)
            if account and account.static_ip_id
            else None
        )
        same_login = (await account_queries.same_logins(db)).get(account_id, [])
    if account is None:
        return {"ok": False, "error": "This broker account doesn't exist.", "kind": "not_found"}
    name = BROKERS[account.broker].spec.name
    if (account.settings or {}).get("disabled"):
        return {
            "ok": False,
            "error": f"{account.label} is disabled, so it places no orders.",
            "kind": "conflict",
        }
    if not account.session or not account.session_expires_at or account.session_expires_at <= utcnow():
        return {"ok": False, "error": f"Log in to {name} first.", "kind": "session_expired"}
    vault = app.state.vault
    try:
        credentials = vault.decrypt(account.credentials)
        session = vault.decrypt(account.session)
        route = route_of(vault, static_ip) if static_ip is not None else None
    except VaultError as exc:
        return {"ok": False, "error": str(exc), "kind": "conflict"}
    return {
        "ok": True,
        "broker": account.broker,
        "credentials": credentials,
        "route": route.to_dict() if route else None,
        "settings": account.settings or {},
        "same_login": same_login,
        "session": {
            "access_token": session["access_token"],
            "expires_at": account.session_expires_at.isoformat(),
            "client_id": account.broker_client_id,
            "user_name": account.broker_user_name,
            "extra": session.get("extra") or {},
        },
    }


MODIFY_REFS = ("modreq:", "modq:", "mod:")


def modify_id_of(ref: str) -> str:
    for prefix in MODIFY_REFS:
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ""


async def open_orders(subscription) -> dict[str, Any]:
    for _ in range(40):
        try:
            info = await subscription.consumer_info()
        except Exception:
            break
        if not info.num_pending and not info.num_ack_pending:
            break
        await asyncio.sleep(0.5)
    since = today_ist() - timedelta(days=1)
    async with ReadSessionLocal() as db:
        parents = list(await queries.open_parents(db))
        children = list(await queries.children_of_intents(db, [p.intent_id for p in parents]))
        intent_ids = list(await queries.intent_ids_since(db, since))
        refs = await queries.modify_refs_since(db, utcnow() - timedelta(days=2))
        found = {ref.removeprefix("modreq:") for ref in refs}
        open_ids = [p.intent_id for p in parents]
        for start in range(0, len(open_ids), 500):
            for ref in await queries.modify_refs_of_intents(db, open_ids[start : start + 500]):
                found.add(modify_id_of(ref))
        modify_ids = sorted(found - {""})
        cancelled = set(await queries.cancel_requested_intents(db, [p.intent_id for p in parents]))
    by_parent: dict[str, list[dict]] = {}
    for child in children:
        by_parent.setdefault(child.intent_id, []).append(
            {name: getattr(child, name) for name in ("client_id", *CHILD_FIELDS)}
        )
    orders = []
    ignored = []
    for parent in parents:
        if parent.version == 0:
            ignored.append(parent.intent_id)
            continue
        item = {name: getattr(parent, name) for name in ("intent_id", "account_id", *PARENT_FIELDS)}
        item["expiry"] = parent.expiry.isoformat() if parent.expiry else None
        item["created_at"] = parent.created_at.isoformat()
        item["children"] = by_parent.get(parent.intent_id, [])
        item["cancel_requested"] = parent.intent_id in cancelled or parent.reason == CANCELLING
        orders.append(item)
    return {
        "ok": True,
        "orders": orders,
        "intent_ids": sorted({*intent_ids, *ignored}),
        "modify_ids": modify_ids,
        "ignored": ignored,
    }
