import asyncio
from typing import Literal

from fastapi import Request

from brokers import BROKERS
from brokers.shared.base import failure
from core.messaging.messaging import ENGINE_BOOK

from ...database import accounts as account_queries
from ...database import book as queries
from ...database.session import Db
from ...models import BrokerAccount
from ...schemas.book import BookOut, BookState, MaxAge, OrderBookOut, PositionsOut
from ...schemas.envelope import Envelope, per_account, single
from ..accounts.accounts_sessions import expire_session, get_account, stored_session

ENGINE_WAIT = 25.0

Kind = Literal["orders", "positions"]


def _order_key(order: dict) -> tuple[str, str]:
    return (str(order.get("exchange_at") or order.get("placed_at") or ""), str(order.get("order_id") or ""))


def _position_key(position: dict) -> tuple[str, str]:
    instrument = position.get("instrument") or {}
    return (
        str(instrument.get("display_name") or instrument.get("symbol") or ""),
        str(position.get("product") or ""),
    )


def _sorted(kind: Kind, rows: list[dict]) -> list[dict]:
    if kind == "orders":
        return sorted(rows, key=_order_key, reverse=True)
    return sorted(rows, key=_position_key)


def _out(kind: Kind, account: BrokerAccount, reply: dict, state: BookState | None = None) -> BookOut:
    model = OrderBookOut if kind == "orders" else PositionsOut
    state = state or reply.get("state") or "error"
    return model.model_validate(
        {
            "account_id": account.id,
            "label": account.label,
            "broker": account.broker,
            "broker_name": BROKERS[account.broker].spec.name,
            "state": state,
            "error": reply.get("error"),
            "failure": reply.get("failure"),
            "fetched_at": reply.get("fetched_at"),
            "age_ms": reply.get("age_ms"),
            kind: _sorted(kind, reply.get(kind) or []) if state == "ok" else [],
        }
    )


async def _ask(
    request: Request, kind: Kind, account: BrokerAccount, max_age_ms: int
) -> tuple[BookOut, str | None]:
    if stored_session(request, account) is None:
        logged_out = {"error": "Not logged in.", "failure": failure("session_expired")}
        return _out(kind, account, logged_out, "logged_out"), None
    reply = await request.app.state.messaging.request(
        ENGINE_BOOK, {"account_id": account.id, "kind": kind, "max_age_ms": max_age_ms}, wait=ENGINE_WAIT
    )
    if reply is None:
        silent = {
            "error": "The order engine isn't answering. Try again shortly.",
            "failure": failure("unavailable"),
        }
        return _out(kind, account, silent, "error"), None
    out = _out(kind, account, reply)
    return out, (out.error or "The broker ended the session.") if out.state == "expired" else None


async def _books(
    request: Request, db: Db, kind: Kind, accounts: list[BrokerAccount], max_age_ms: int
) -> list:
    await db.commit()
    results = await asyncio.gather(*(_ask(request, kind, account, max_age_ms) for account in accounts))
    for account, (_, expired) in zip(accounts, results, strict=True):
        if expired is not None:
            await expire_session(request, db, account.id, expired)
    books = [out for out, _ in results]
    if kind == "orders":
        await _mark_ours(db, books)
    return books


async def _mark_ours(db: Db, books: list) -> None:
    if not any(book.orders for book in books):
        return
    same = await account_queries.same_logins(db)
    wanted = {
        (account_id, row.order_id)
        for book in books
        for account_id in same.get(book.account_id, [book.account_id])
        for row in book.orders
    }
    pairs = list(wanted)
    ours: dict[tuple[int, str], tuple[str, str | None]] = {}
    for start in range(0, len(pairs), 400):
        chunk = pairs[start : start + 400]
        children = await queries.placed_children(db, chunk)
        for account_id, order_id, client_id, intent_id in children:
            ours[(account_id, order_id)] = (client_id, intent_id)
        tests = await queries.placed_test_orders(db, chunk)
        for account_id, order_id, tag in tests:
            ours.setdefault((account_id, order_id), (tag, None))
    for book in books:
        accounts = same.get(book.account_id, [book.account_id])
        for row in book.orders:
            found = next((ours[key] for a in accounts if (key := (a, row.order_id)) in ours), None)
            if found is not None:
                row.placed_by_volrix = True
                row.client_id, row.intent_id = found[0], found[1]


async def _all(db: Db) -> list[BrokerAccount]:
    return list((await queries.accounts_by_creation(db)).all())


def _many(books: list) -> Envelope:
    return per_account(books)


def _one(book) -> Envelope:
    return single(book, book.state, book.error, book.failure)


async def all_order_books(request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return _many(await _books(request, db, "orders", await _all(db), max_age_ms))


async def all_positions(request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return _many(await _books(request, db, "positions", await _all(db), max_age_ms))


async def account_order_book(account_id: int, request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    account = await get_account(db, account_id)
    return _one((await _books(request, db, "orders", [account], max_age_ms))[0])


async def account_positions(account_id: int, request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    account = await get_account(db, account_id)
    return _one((await _books(request, db, "positions", [account], max_age_ms))[0])
