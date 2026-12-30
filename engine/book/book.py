from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from collections.abc import Hashable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol

from brokers.delta.rupees import in_rupees, usd_inr
from brokers.shared.base import BrokerError, RateLimited, SessionExpired, failure
from brokers.shared.capabilities import ORDER_BOOK, OTHER
from brokers.shared.orders import BrokerOrder, BrokerPosition, BrokerRef
from core.catalog.instrument_lookup import Candidate
from core.catalog.instruments import BrokerSymbol, Instrument, broker_mapping
from core.trading.orders import unit_name

from ..orders.ratelimit import PLACE

if TYPE_CHECKING:
    from ..orders.core import Engine

log = logging.getLogger("volrix.engine.book")

Kind = Literal["orders", "positions"]
KINDS: tuple[Kind, ...] = ("orders", "positions")
DEFAULT_MAX_AGE = 1.0
READ_TIMEOUT = 20.0
STALE_LIMIT = 10.0
RATE_LIMIT_BACKOFF = 4.0
OUR_TAG = re.compile(r"vx[a-z2-7]{12}[0-9a-z]{2,}")


def placed_by_volrix(client_id: str | None) -> bool:
    return bool(client_id) and OUR_TAG.fullmatch(client_id.strip().lower()) is not None


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def currency_of(broker: str, instrument: Instrument | None) -> str:
    if broker == "delta" or (instrument is not None and instrument.segment == "DELTA_FO"):
        return "USD"
    return "INR"


def _times(value: Decimal | None, rate: Decimal) -> str | None:
    return _money(in_rupees(value, rate))


def _iso(value: datetime | date | None) -> str | None:
    return None if value is None else value.isoformat()


class InstrumentSource(Protocol):
    generation: Hashable

    def get(self, key: str) -> Instrument | None: ...

    async def fetch(self, key: str) -> Instrument | None: ...

    async def fetch_many(self, keys: Iterable[str]) -> dict[str, Instrument | None]: ...

    async def candidates(
        self, broker: str, tokens: Iterable[str], symbols: Iterable[str]
    ) -> list[Candidate] | None: ...


REF_CACHE_SIZE = 4096
_UNKNOWN = object()


class Resolver:
    def __init__(self, cache_size: int = REF_CACHE_SIZE) -> None:
        self.cache_size = cache_size
        self._refs: OrderedDict[tuple[str, BrokerRef], str | None] = OrderedDict()
        self._generation: Hashable = None

    async def resolve(
        self, source: InstrumentSource | None, broker: str, ref: BrokerRef | None
    ) -> Instrument | None:
        return (await self.resolve_many(source, broker, [ref]))[0]

    async def resolve_many(
        self, source: InstrumentSource | None, broker: str, refs: list[BrokerRef | None]
    ) -> list[Instrument | None]:
        if source is None:
            return [None] * len(refs)
        generation = source.generation
        if generation != self._generation:
            self._refs.clear()
            self._generation = generation
        keys: dict[BrokerRef, Any] = {}
        for ref in refs:
            if ref is None or ref in keys:
                continue
            cached = self._refs.get((broker, ref), _UNKNOWN)
            if cached is not _UNKNOWN:
                self._refs.move_to_end((broker, ref))
            keys[ref] = cached
        pending = [ref for ref, key in keys.items() if key is _UNKNOWN]
        if pending:
            found = await self._find(source, broker, pending)
            if self._generation == generation:
                for ref in pending:
                    if ref in found:
                        self._refs[(broker, ref)] = found[ref]
                while len(self._refs) > self.cache_size:
                    self._refs.popitem(last=False)
            for ref in pending:
                keys[ref] = found.get(ref)
        wanted = {key for key in keys.values() if key is not None}
        instruments = await source.fetch_many(wanted) if wanted else {}
        return [
            instruments.get(keys[ref]) if ref is not None and keys[ref] is not None else None for ref in refs
        ]

    @staticmethod
    async def _find(
        source: InstrumentSource, broker: str, refs: list[BrokerRef]
    ) -> dict[BrokerRef, str | None]:
        found: dict[BrokerRef, str | None] = {}
        known: dict[str, Instrument | None] = {}
        by_key = [ref for ref in refs if ref.key]
        if by_key:
            known = await source.fetch_many({ref.key for ref in by_key})
            for ref in by_key:
                if ref.key not in known:
                    continue
                if known[ref.key] is not None or broker == "paper":
                    found[ref] = ref.key if known[ref.key] is not None else None
        rest = [ref for ref in refs if ref not in found and (not ref.key or ref.key in known)]
        if broker == "paper":
            found.update(dict.fromkeys(rest))
            return found
        tokens = {token for ref in rest if (token := _token(ref)) is not None}
        symbols = {name for ref in rest for name in _symbols(ref)}
        if not tokens and not symbols:
            found.update(dict.fromkeys(rest))
            return found
        candidates = await source.candidates(broker, tokens, symbols)
        if candidates is None:
            return found
        index = _Index.build((c.key, c.mapping) for c in candidates)
        for ref in rest:
            found[ref] = index.find(ref)
        return found


def _token(ref: BrokerRef) -> str | None:
    return str(ref.token).strip() if ref.token else None


def _symbols(ref: BrokerRef) -> list[str]:
    if not ref.symbol:
        return []
    symbol = ref.symbol.strip().upper()
    candidates = [symbol]
    if ":" in symbol:
        candidates.append(symbol.split(":", 1)[1])
    return candidates


@dataclass
class _Index:
    by_token: dict[tuple[str, str], str]
    by_symbol: dict[tuple[str, str], str]
    by_bare_symbol: dict[str, str | None]

    @classmethod
    def build(cls, mappings: Iterable[tuple[str, BrokerSymbol]]) -> _Index:
        by_token: dict[tuple[str, str], str] = {}
        by_symbol: dict[tuple[str, str], str] = {}
        bare: dict[str, str | None] = {}
        for key, mapped in mappings:
            exchange = (mapped.exchange or "").upper()
            if mapped.token:
                by_token.setdefault((exchange, str(mapped.token).strip()), key)
            if mapped.symbol:
                symbol = mapped.symbol.strip().upper()
                by_symbol.setdefault((exchange, symbol), key)
                bare[symbol] = None if symbol in bare and bare[symbol] != key else key
        return cls(by_token, by_symbol, bare)

    def find(self, ref: BrokerRef) -> str | None:
        exchange = (ref.exchange or "").strip().upper()
        token = _token(ref)
        if token is not None and (found := self.by_token.get((exchange, token))):
            return found
        names = _symbols(ref)
        for name in names:
            if found := self.by_symbol.get((exchange, name)):
                return found
        for name in names:
            if found := self.by_bare_symbol.get(name):
                return found
        return None


def instrument_json(instrument: Instrument | None) -> dict[str, Any] | None:
    if instrument is None:
        return None
    return {
        "key": instrument.key,
        "segment": instrument.segment,
        "exchange": instrument.exchange,
        "token": str(instrument.token),
        "symbol": instrument.symbol,
        "display_name": instrument.display_name,
        "name": instrument.name,
        "instrument_type": instrument.instrument_type,
        "expiry": _iso(instrument.expiry),
        "strike": _money(instrument.strike),
        "lot_size": instrument.lot_size,
        "tick_size": _money(instrument.tick_size),
    }


def broker_instrument_json(ref: BrokerRef | None) -> dict[str, Any]:
    ref = ref or BrokerRef()
    return {"exchange": ref.exchange, "token": ref.token, "symbol": ref.symbol}


class _Units:
    def __init__(self, instrument: Instrument | None, broker: str, quantities: list[int | None]):
        self.multiplier = 1
        self.unit = "broker"
        if instrument is None:
            return
        mapped = broker_mapping(instrument, broker)
        multiplier = mapped.qty_multiplier if mapped is not None else None
        if not multiplier or multiplier < 1:
            return
        if any(q is not None and q % multiplier for q in quantities):
            return
        self.multiplier = multiplier
        self.unit = unit_name(instrument.segment)

    def __call__(self, quantity: int | None) -> int | None:
        return None if quantity is None else quantity // self.multiplier


def order_json(row: BrokerOrder, instrument: Instrument | None, broker: str) -> dict[str, Any]:
    units = _Units(instrument, broker, [row.quantity, row.filled_qty, row.pending_qty, row.cancelled_qty])
    return {
        "order_id": row.broker_order_id,
        "exchange_order_id": row.exchange_order_id,
        "client_id": row.client_id,
        "placed_by_volrix": placed_by_volrix(row.client_id),
        "instrument": instrument_json(instrument),
        "broker_instrument": broker_instrument_json(row.instrument),
        "side": row.side,
        "product": row.product,
        "order_type": row.order_type,
        "validity": row.validity,
        "after_market": row.after_market,
        "currency": currency_of(broker, instrument),
        "quantity_unit": units.unit,
        "quantity": units(row.quantity),
        "filled_qty": units(row.filled_qty),
        "pending_qty": units(row.pending_qty),
        "cancelled_qty": units(row.cancelled_qty),
        "price": _money(row.price),
        "trigger_price": _money(row.trigger_price),
        "average_price": _money(row.average_price),
        "status": str(row.status),
        "broker_status": row.broker_status,
        "message": row.message,
        "placed_at": _iso(row.placed_at),
        "exchange_at": _iso(row.exchange_at),
    }


def position_json(row: BrokerPosition, instrument: Instrument | None, broker: str) -> dict[str, Any]:
    units = _Units(instrument, broker, [row.net_qty, row.buy_qty, row.sell_qty, row.overnight_qty])
    currency = currency_of(broker, instrument)
    inr = None
    if currency == "USD":
        rate = usd_inr()
        inr = {
            "rate": _money(rate),
            **{
                name: _times(getattr(row, name), rate)
                for name in (
                    "buy_avg",
                    "sell_avg",
                    "net_avg",
                    "last_price",
                    "realised_pnl",
                    "unrealised_pnl",
                    "pnl",
                )
            },
        }
    return {
        "currency": currency,
        "inr": inr,
        "instrument": instrument_json(instrument),
        "broker_instrument": broker_instrument_json(row.instrument),
        "product": row.product,
        "quantity_unit": units.unit,
        "net_qty": units(row.net_qty),
        "buy_qty": units(row.buy_qty),
        "sell_qty": units(row.sell_qty),
        "overnight_qty": units(row.overnight_qty),
        "buy_avg": _money(row.buy_avg),
        "sell_avg": _money(row.sell_avg),
        "net_avg": _money(row.net_avg),
        "last_price": _money(row.last_price),
        "realised_pnl": _money(row.realised_pnl),
        "unrealised_pnl": _money(row.unrealised_pnl),
        "pnl": _money(row.pnl),
    }


@dataclass
class _Snapshot:
    broker: str
    rows: list
    at: float
    fetched_at: datetime


class BookService:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.resolver = Resolver()
        self.cache: dict[tuple[int, Kind], _Snapshot] = {}
        self.inflight: dict[tuple[int, Kind], asyncio.Task] = {}
        self.same_login: dict[int, tuple[int, ...]] = {}

    def remember(self, account_id: int, broker: str, kind: Kind, rows: list) -> None:
        self.cache[(account_id, kind)] = _Snapshot(broker, rows, self.engine.clock.now(), datetime.now(UTC))

    def forget(self, account_id: int) -> None:
        for kind in KINDS:
            self.cache.pop((account_id, kind), None)

    async def read(self, account_id: int, kind: Kind, max_age: float = DEFAULT_MAX_AGE) -> dict[str, Any]:
        if kind not in KINDS:
            return self._envelope(
                account_id,
                None,
                kind,
                "error",
                error=f"Unknown book {kind!r}.",
                failure=failure("invalid_request"),
            )
        key = (account_id, kind)
        cached = self.cache.get(key)
        if cached is not None and max_age > 0 and self.engine.clock.now() - cached.at <= max_age:
            return await self._answer(account_id, kind, cached)
        try:
            result = await self._shared(account_id, kind)
        except Exception:
            log.exception("Reading the %s of account %s failed", kind, account_id)
            return self._envelope(
                account_id,
                None,
                kind,
                "error",
                error="The engine couldn't read the book.",
                failure=failure("unavailable"),
            )
        if isinstance(result, _Snapshot):
            return await self._answer(account_id, kind, result)
        return result

    async def refresh(self, account_id: int, kind: Kind = "orders") -> str:
        try:
            result = await self._shared(account_id, kind)
        except Exception:
            log.exception("Reading the %s of account %s failed", kind, account_id)
            return "error"
        return "ok" if isinstance(result, _Snapshot) else str(result.get("state") or "error")

    async def _shared(self, account_id: int, kind: Kind) -> _Snapshot | dict[str, Any]:
        key = (account_id, kind)
        task = self.inflight.get(key)
        if task is None or task.done():
            task = asyncio.ensure_future(self._fetch(account_id, kind))
            self.inflight[key] = task
            task.add_done_callback(lambda done, key=key: self._finished(key, done))
        return await asyncio.shield(task)

    def _finished(self, key: tuple[int, Kind], task: asyncio.Task) -> None:
        if self.inflight.get(key) is task:
            del self.inflight[key]
        if not task.cancelled():
            task.exception()

    async def _fetch(self, account_id: int, kind: Kind) -> _Snapshot | dict[str, Any]:
        from ..models.access import AccountUnavailable

        engine = self.engine
        try:
            access = await engine.credentials.get(account_id)
        except AccountUnavailable as exc:
            return self._envelope(
                account_id, None, kind, "logged_out", error=str(exc), failure=failure(exc.kind)
            )
        self.same_login[account_id] = access.same_login
        broker = access.broker
        adapter = engine.adapters.get(broker)
        if adapter is not None:
            adapter = engine.adapter(engine.account(account_id, broker), access)
        reader = getattr(adapter, "order_book" if kind == "orders" else "positions", None)
        if reader is None:
            name = engine.capabilities[broker].name if broker in engine.capabilities else broker
            return self._envelope(
                account_id,
                broker,
                kind,
                "unsupported",
                error=f"Volrix can't read {name}'s {kind} yet.",
                failure=failure("unsupported"),
            )
        account = engine.account(account_id, broker)
        account.used_at = engine.clock.now()

        async def call() -> list | _Snapshot:
            if kind == "orders":
                if not await account.limits.acquire_read(ORDER_BOOK):
                    cached = self.cache.get((account_id, kind))
                    if cached is not None and engine.clock.now() - cached.at <= STALE_LIMIT:
                        return cached
                    if account.limits.wide is not None:
                        await account.limits.wide.acquire(PLACE)
            else:
                await account.limits.acquire(OTHER, PLACE)
            return await reader(access.credentials, access.session)

        if kind == "orders":
            wait = account.limits[ORDER_BOOK].wait_time()
            if wait >= READ_TIMEOUT:
                cached = self.cache.get((account_id, kind))
                if cached is not None:
                    return cached
                name = engine.capabilities[broker].name if broker in engine.capabilities else broker
                return self._envelope(
                    account_id,
                    broker,
                    kind,
                    "error",
                    error=f"Volrix is spacing out {name}'s order book reads to stay inside {name}'s rate "
                    f"limit; the next read is possible in about {wait:.0f} seconds.",
                    failure=failure("rate_limited"),
                )
        try:
            rows = await asyncio.wait_for(call(), READ_TIMEOUT)
        except SessionExpired as exc:
            engine.credentials.invalidate(account_id)
            self.forget(account_id)
            return self._envelope(
                account_id, broker, kind, "expired", error=exc.message, failure=exc.to_error()
            )
        except RateLimited as exc:
            account.limits.backoff(ORDER_BOOK if kind == "orders" else OTHER, RATE_LIMIT_BACKOFF)
            return self._envelope(
                account_id, broker, kind, "error", error=exc.message, failure=exc.to_error()
            )
        except BrokerError as exc:
            engine.route_failed(account, access, exc)
            return self._envelope(
                account_id, broker, kind, "error", error=exc.message, failure=exc.to_error()
            )
        except TimeoutError:
            name = engine.capabilities[broker].name if broker in engine.capabilities else broker
            return self._envelope(
                account_id,
                broker,
                kind,
                "error",
                error=f"{name} didn't answer within {READ_TIMEOUT:.0f} seconds.",
                failure=failure("unreachable"),
            )
        if isinstance(rows, _Snapshot):
            return rows
        snapshot = _Snapshot(broker, list(rows or []), engine.clock.now(), datetime.now(UTC))
        self.cache[(account_id, kind)] = snapshot
        return snapshot

    async def _answer(self, account_id: int, kind: Kind, snapshot: _Snapshot) -> dict[str, Any]:
        broker = snapshot.broker
        convert = order_json if kind == "orders" else position_json
        found = await self.resolver.resolve_many(
            self.engine.master(), broker, [row.instrument for row in snapshot.rows]
        )
        rows = [
            convert(row, instrument, broker) for row, instrument in zip(snapshot.rows, found, strict=True)
        ]
        age = max(self.engine.clock.now() - snapshot.at, 0.0)
        envelope = self._envelope(
            account_id,
            broker,
            kind,
            "ok",
            rows=rows,
            fetched_at=snapshot.fetched_at,
            age_ms=round(age * 1000),
        )
        return {**envelope, "same_login": list(self.same_login.get(account_id, ()))}

    @staticmethod
    def _envelope(
        account_id: int,
        broker: str | None,
        kind: str,
        state: str,
        *,
        error: str | None = None,
        failure: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
        fetched_at: datetime | None = None,
        age_ms: int | None = None,
    ) -> dict[str, Any]:
        return {
            "account_id": account_id,
            "broker": broker,
            "kind": kind,
            "state": state,
            "error": error,
            "failure": failure,
            "fetched_at": _iso(fetched_at),
            "age_ms": age_ms,
            kind: rows or [],
        }
