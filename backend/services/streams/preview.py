from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BrokerError, Session
from brokers.network.route import Route
from brokers.shared.base import RouteError
from brokers.shared.capabilities import INDEX_CODES, QUOTE_BATCH, STREAMS
from brokers.shared.quotes import Pacer
from core.catalog.delta_products import DeltaProducts
from core.catalog.instrument_catalog import Catalog
from core.marketdata.settings import KEY as MARKET_DATA_KEY
from core.marketdata.settings import load as load_market_data
from core.scheduling.market_calendar import BSE_FO, MCX_FO, NSE_EQ, NSE_FO
from core.streams import (
    DELTA_CRYPTO,
    Plan,
    Reference,
    Resolved,
    Resolver,
    Selection,
    StreamAccount,
    Universe,
    always_on_instruments,
    plan,
    quote_items,
)
from core.streams import delta as delta_streams

from ...database import streams as queries
from ...database.calendar_store import current_calendar
from ...database.session import utcnow
from ...database.updates import load_setting
from ...models import BrokerAccount, StaticIp
from ..access.crypto import VaultError
from ..accounts.accounts_clients import broker_client, vault
from ..accounts.accounts_sessions import stored_session
from ..accounts.static_ips import note_route_failure, route_of
from ..instruments import delta as delta_master
from .universes import as_universe

log = logging.getLogger("volrix.streams")

QUOTE_TIMEOUT = 25.0
DELTA_TIMEOUT = 10.0


@dataclass
class Quoter:
    account: BrokerAccount
    credentials: dict[str, str]
    session: Session
    route: Route | None = None


@dataclass
class Quotes:
    prices: dict[str, Decimal] = field(default_factory=dict)
    by: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    tried: bool = False


@dataclass
class Preview:
    catalog: Catalog
    plan: Plan
    quotes: Quotes
    references: list[Reference]
    accounts: dict[int, BrokerAccount]
    live: bool
    trading_days: dict = field(default_factory=dict)
    public: dict[str, Decimal] = field(default_factory=dict)


def stream_account(account: BrokerAccount, logged_in: bool) -> StreamAccount:
    limits = STREAMS.get(account.broker)
    return StreamAccount(
        account.id, account.label, account.broker, logged_in or bool(limits and limits.public)
    )


def delta_api() -> str:
    return (os.environ.get("DELTA_API_URL") or "https://api.india.delta.exchange").rstrip("/")


async def delta_prices(names: list[str], transport: httpx.AsyncBaseTransport | None = None) -> Quotes:
    quotes = Quotes(tried=bool(names))
    wanted = delta_streams.prices_wanted(names)
    if not wanted:
        return quotes
    try:
        async with httpx.AsyncClient(
            base_url=delta_api(), timeout=DELTA_TIMEOUT, transport=transport
        ) as client:
            replies = await asyncio.gather(
                *(client.get(f"/v2/tickers/{symbol}") for symbol in wanted.values()), return_exceptions=True
            )
    except httpx.HTTPError as exc:
        quotes.problems.append(f"Delta's ticker request failed ({type(exc).__name__}).")
        return quotes
    for (key, symbol), reply in zip(wanted.items(), replies, strict=True):
        price = None
        if isinstance(reply, httpx.Response) and reply.status_code == 200:
            try:
                body = reply.json()
            except ValueError:
                body = {}
            result = body.get("result") if isinstance(body, dict) else None
            price = delta_streams.price_of(result) if isinstance(result, dict) else None
        if price is None:
            quotes.problems.append(f"No live Delta index price from {symbol}'s ticker.")
        else:
            quotes.prices[key] = price
    return quotes


def delta_names(selections: list[Selection]) -> list[str]:
    names: list[str] = []
    for selection in selections:
        if selection.kind == DELTA_CRYPTO and selection.include_options:
            names.extend(n for n in selection.underlyings if n not in names)
    return names


async def load_universes(db: AsyncSession) -> dict[str, Universe]:
    rows = await queries.universes(db)
    return {row.key: as_universe(row) for row in rows}


def quoters(
    app: FastAPI, accounts: dict[int, BrokerAccount], static_ips: dict[int, StaticIp] | None = None
) -> dict[int, Quoter]:
    out = {}
    for account_id, account in accounts.items():
        if account.broker not in QUOTE_BATCH:
            continue
        row = (static_ips or {}).get(account.static_ip_id) if account.static_ip_id is not None else None
        try:
            session = stored_session(app, account)
            credentials = vault(app).decrypt(account.credentials) if session else None
            route = route_of(vault(app), row) if session and row is not None else None
        except VaultError:
            continue
        if session and credentials:
            out[account_id] = Quoter(account, credentials, session, route)
    return out


def pacer(app: FastAPI, account: BrokerAccount) -> Pacer:
    pacers: dict[int, Pacer] = app.state.quote_pacers
    if account.id not in pacers or pacers[account.id].broker != account.broker:
        pacers[account.id] = Pacer.for_broker(account.broker)
    return pacers[account.id]


def preferences(
    selections: list[Selection], references: list[Reference], resolver: Resolver
) -> dict[str, list[int]]:
    wanted: dict[str, list[int]] = {}
    for selection in selections:
        if not selection.include_options:
            continue
        order = list(selection.accounts) + ([selection.backup] if selection.backup else [])
        for reference in resolver.references([selection]):
            current = wanted.setdefault(reference.key, [])
            current.extend(a for a in order if a not in current)
    for reference in references:
        wanted.setdefault(reference.key, [])
    return wanted


async def fetch_prices(
    app: FastAPI, catalog: Catalog, wanted: dict[str, list[int]], available: dict[int, Quoter]
) -> Quotes:
    quotes = Quotes(tried=bool(wanted))
    if not wanted:
        return quotes
    if not available:
        quotes.problems.append("No account is logged in, so ATM strikes can't come from a live price.")
        return quotes
    available = {a: q for a, q in available.items() if q.account.broker in QUOTE_BATCH}
    if not available:
        quotes.problems.append(
            "No logged-in account can fetch live prices, so ATM strikes can't come from a live price."
        )
        return quotes
    instruments = await asyncio.to_thread(catalog.get_many, list(wanted))
    order = {
        key: [a for a in prefs if a in available] + [a for a in available if a not in prefs]
        for key, prefs in wanted.items()
    }
    failed: set[int] = set()
    pending = [key for key in wanted if key in instruments]
    while pending:
        groups: dict[int, list[str]] = {}
        for key in pending:
            account_id = next((a for a in order[key] if a not in failed), None)
            if account_id is not None:
                groups.setdefault(account_id, []).append(key)
        if not groups:
            break
        results = await asyncio.gather(
            *(_quote(app, available[a], [instruments[k] for k in keys]) for a, keys in groups.items())
        )
        for (account_id, keys), (prices, problem) in zip(groups.items(), results, strict=True):
            for key, price in prices.items():
                quotes.prices[key] = price
                quotes.by[key] = account_id
            if problem:
                quotes.problems.append(problem)
                failed.add(account_id)
            for key in keys:
                if key not in prices:
                    order[key] = [a for a in order[key] if a != account_id]
        pending = [key for key in pending if key not in quotes.prices and order[key]]
    missing = [key for key in wanted if key not in quotes.prices]
    if missing:
        names = ", ".join(instruments[k].display_name if k in instruments else k for k in missing[:6])
        quotes.problems.append(f"No live price for {names}.")
    return quotes


async def _quote(app: FastAPI, quoter: Quoter, instruments) -> tuple[dict[str, Decimal], str | None]:
    broker = quoter.account.broker
    items = quote_items(instruments, broker)
    if not items:
        return {}, None
    client = broker_client(app, broker, quoter.route)
    try:
        prices = await asyncio.wait_for(
            client.last_prices(quoter.credentials, quoter.session, items, pacer(app, quoter.account)),
            QUOTE_TIMEOUT,
        )
    except TimeoutError:
        return {}, f"{quoter.account.label}: the quote request timed out."
    except RouteError as exc:
        await note_route_failure(exc.route_id, exc.message, quoter.account.id)
        return {}, f"{quoter.account.label}: {exc.message}"
    except BrokerError as exc:
        return {}, f"{quoter.account.label}: {exc.message}"
    except Exception:
        log.exception("Quote call to %s failed", broker)
        return {}, f"{quoter.account.label}: the quote request failed."
    return prices, None


async def build(
    app: FastAPI,
    db: AsyncSession,
    catalog: Catalog,
    selections: list[Selection],
    *,
    live: bool = True,
    keep: Iterable[str] = (),
) -> Preview:
    accounts = {a.id: a for a in await queries.accounts_in_order(db)}
    universes = await load_universes(db)
    static_ips = {row.id: row for row in await queries.static_ips(db)}
    available = quoters(app, accounts, static_ips)
    now = utcnow()
    calendar = await current_calendar(db, now)
    market_data = load_market_data(await load_setting(db, MARKET_DATA_KEY))
    await db.commit()
    trading_days = {
        segment: max(calendar.session_date(segment, now), catalog.day)
        for segment in (NSE_EQ, NSE_FO, BSE_FO, MCX_FO)
    }
    products: DeltaProducts | None = await asyncio.to_thread(delta_master.current)
    resolver = Resolver(catalog, trading_days=trading_days, delta_products=products, now=now, keep=keep)
    active = [s for s in selections if s.enabled]
    references = await asyncio.to_thread(resolver.references, active)
    quotes = Quotes()
    public = Quotes()
    if live:
        wanted = await asyncio.to_thread(preferences, active, references, resolver)
        quotes, public = await asyncio.gather(
            fetch_prices(app, catalog, wanted, available),
            delta_prices(delta_names(active), getattr(app.state, "delta_transport", None)),
        )
        quotes.problems.extend(public.problems)
    prices = {**quotes.prices, **public.prices}

    def work() -> Plan:
        resolved: list[Resolved] = [
            resolver.resolve(s, prices, universes, greeks=market_data.greeks) for s in selections
        ]
        streams = {aid: stream_account(a, aid in available) for aid, a in accounts.items()}
        return plan(
            resolved,
            streams,
            open_interest=market_data.open_interest,
            always_on=always_on_instruments(catalog),
            single_source=True,
        )

    result = await asyncio.to_thread(work)
    return Preview(catalog, result, quotes, references, accounts, live, trading_days, public.prices)


def sample_symbol(instrument, broker: str) -> str:
    mapped = instrument.brokers.get(broker)
    if mapped is not None:
        return mapped.symbol
    if instrument.key in INDEX_CODES.get(broker, {}):
        return instrument.display_name
    return instrument.symbol
