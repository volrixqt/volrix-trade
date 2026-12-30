from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import Request

from core.catalog import delta_products

from ...database import accounts as account_queries
from ...database import reconcile as queries
from ...database.session import Db
from ...models import BrokerAccount, Leg
from ...schemas.book import MaxAge
from ...schemas.reconcile import Day, LegHoldingOut, ReconcileOut
from ..accounts.accounts_sessions import expire_session, get_account
from ..instruments import delta
from .book import _all, _ask, _mark_ours
from .orders import today_ist
from .reconcile_compare import reconcile
from .reconcile_values import number, text


def _leg_uid(intent_id: str) -> str | None:
    parts = intent_id.split(".")
    return parts[1] if len(parts) >= 3 and parts[0] == "lg" and parts[1] else None


async def _our_orders(db: Db, account_ids: list[int], day: date) -> dict[int, list[dict]]:
    parents = list(await queries.orders_of_day(db, account_ids, day))
    children: dict[str, list[dict]] = {}
    intent_ids = [parent.intent_id for parent in parents]
    for start in range(0, len(intent_ids), 400):
        chunk = intent_ids[start : start + 400]
        for child in await queries.children_of(db, chunk):
            children.setdefault(child.intent_id, []).append(
                {
                    name: getattr(child, name)
                    for name in (
                        "client_id",
                        "seq",
                        "quantity",
                        "order_type",
                        "price",
                        "status",
                        "filled_qty",
                        "average_price",
                        "broker_order_id",
                        "exchange_order_id",
                        "broker_status",
                        "placed_at",
                        "exchange_at",
                    )
                }
            )
    uids = {_leg_uid(parent.intent_id) for parent in parents} - {None}
    leg_names: dict[str, str] = {}
    for start in range(0, len(uids), 400):
        chunk = sorted(uids)[start : start + 400]
        for uid, name, leg_id in await queries.leg_names_of(db, chunk):
            leg_names[uid] = name or leg_id
    strategy_names: dict[str, str] = {}
    if any(parent.strategy_id for parent in parents):
        for strategy_id, name in await queries.strategy_names(db):
            strategy_names[str(strategy_id)] = name
    out: dict[int, list[dict]] = {}
    for parent in parents:
        uid = _leg_uid(parent.intent_id)
        out.setdefault(parent.account_id, []).append(
            {
                "intent_id": parent.intent_id,
                "strategy_id": parent.strategy_id,
                "strategy_name": strategy_names.get(str(parent.strategy_id)) if parent.strategy_id else None,
                "leg_uid": uid,
                "leg": leg_names.get(uid) if uid else None,
                "source": parent.source,
                "instrument": parent.instrument,
                "instrument_name": parent.instrument_name,
                "product": parent.product,
                "side": parent.side,
                "order_type": parent.order_type,
                "quantity_unit": parent.quantity_unit,
                "lot_size": parent.lot_size,
                "average_price": parent.average_price,
                "children": children.get(parent.intent_id, []),
            }
        )
    return out


Holdings = dict[tuple[str, str | None], list[LegHoldingOut]]


async def _open_legs(db: Db) -> dict[int, Holdings]:
    rows = list(await queries.open_legs(db))
    held: list[tuple[int, Leg, dict, int, list[str]]] = []
    for row in rows:
        for account in (row.snapshot or {}).get("accounts") or []:
            try:
                lots = int(account.get("entered") or 0) - int(account.get("exited") or 0)
                account_id = int(account.get("account_id"))
            except (TypeError, ValueError):
                continue
            if lots <= 0:
                continue
            intents = [
                str(item.get("intent_id")) for item in account.get("orders") or [] if item.get("intent_id")
            ]
            held.append((account_id, row, account, lots, intents))
    wanted = [intent for *_, intents in held for intent in intents]
    products: dict[str, str] = {}
    for start in range(0, len(wanted), 400):
        chunk = wanted[start : start + 400]
        for intent_id, product in await queries.products_of(db, chunk):
            products[intent_id] = product
    names: dict[str, str] = {}
    if held:
        for strategy_id, name in await queries.strategy_names(db):
            names[str(strategy_id)] = name
    out: dict[int, Holdings] = {}
    for account_id, row, account, lots, intents in held:
        product = next((products[intent] for intent in intents if intent in products), None)
        entry = number(account.get("entry_avg"))
        out.setdefault(account_id, {}).setdefault((row.instrument, product), []).append(
            LegHoldingOut(
                uid=row.uid,
                strategy_id=str(row.strategy_id),
                strategy_name=names.get(str(row.strategy_id)),
                leg=row.name or row.leg_id,
                symbol=row.symbol,
                product=product,
                side=row.side,
                lots=lots,
                entry_avg=text(entry),
            )
        )
    return out


def _merged(parts: list[Holdings]) -> Holdings:
    out: Holdings = {}
    for part in parts:
        for key, items in part.items():
            out.setdefault(key, []).extend(items)
    return out


def _leg_totals(holdings: Holdings) -> dict[tuple[str, str | None], int]:
    return {
        key: sum(item.lots if item.side == "buy" else -item.lots for item in items)
        for key, items in holdings.items()
    }


def _value_points(keys: set[str]) -> dict[str, Decimal]:
    wanted = [key for key in keys if delta_products.is_delta_key(key)]
    if not wanted:
        return {}
    products = delta.current()
    out: dict[str, Decimal] = {}
    for key in wanted:
        product = products.get(key) if products is not None else None
        if product is not None and product.contract_value:
            out[key] = product.contract_value
    return out


async def _reconcile(
    request: Request, db: Db, accounts: list[BrokerAccount], day: date, max_age_ms: int
) -> list[ReconcileOut]:
    await db.commit()
    asks = [(kind, account) for account in accounts for kind in ("positions", "orders")]
    results = await asyncio.gather(*(_ask(request, kind, account, max_age_ms) for kind, account in asks))
    expired: dict[int, str] = {}
    books: dict[tuple[int, str], Any] = {}
    for (kind, account), (out, message) in zip(asks, results, strict=True):
        books[(account.id, kind)] = out
        if message is not None:
            expired[account.id] = message
    for account_id, message in expired.items():
        await expire_session(request, db, account_id, message)
    await _mark_ours(db, [books[(account.id, "orders")] for account in accounts])
    same = await account_queries.same_logins(db)
    logins = {account.id: same.get(account.id, [account.id]) for account in accounts}
    ours = await _our_orders(db, sorted({i for ids in logins.values() for i in ids}), day)
    legs = await _open_legs(db)
    await db.commit()
    today = today_ist()
    keys = {
        str((row.instrument.key if row.instrument else "") or "")
        for account in accounts
        for row in books[(account.id, "positions")].positions
    } | {order["instrument"] for orders in ours.values() for order in orders}
    points = _value_points(keys)
    out: list[ReconcileOut] = []
    for account in accounts:
        positions, orders = books[(account.id, "positions")], books[(account.id, "orders")]
        failed = next((book for book in (positions, orders) if book.state != "ok"), None)
        envelope = {
            "account_id": account.id,
            "label": positions.label,
            "broker": positions.broker,
            "broker_name": positions.broker_name,
            "state": failed.state if failed else "ok",
            "error": failed.error if failed else None,
            "fetched_at": positions.fetched_at,
        }
        if failed is not None:
            out.append(
                ReconcileOut(**envelope, day=day, positions_compared=False, problems=0, counts={}, lines=[])
            )
            continue
        holdings = _merged([legs.get(i, {}) for i in logins[account.id]])
        out.append(
            reconcile(
                account=envelope,
                positions=[row.model_dump() for row in positions.positions],
                orders=[row.model_dump() for row in orders.orders],
                ours=[order for i in logins[account.id] for order in ours.get(i, [])],
                day=day,
                today=today,
                legs=_leg_totals(holdings),
                holdings=holdings,
                value_points=points,
            )
        )
    return out


async def reconcile_all(
    request: Request, db: Db, day: date | None = Day, max_age_ms: int = MaxAge
) -> list[ReconcileOut]:
    return await _reconcile(request, db, await _all(db), day or today_ist(), max_age_ms)


async def reconcile_account(
    account_id: int, request: Request, db: Db, day: date | None = Day, max_age_ms: int = MaxAge
) -> ReconcileOut:
    account = await get_account(db, account_id)
    return (await _reconcile(request, db, [account], day or today_ist(), max_age_ms))[0]
