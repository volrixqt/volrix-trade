from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from core.catalog.instruments import Instrument
from core.marketdata import store
from core.scheduling.market_calendar import IST
from core.streams import COMMODITY_UNDERLYINGS, INDEX_UNDERLYINGS
from core.streams.delta import INDEX_INSTRUMENTS
from core.streams.delta import UNDERLYINGS as DELTA_UNDERLYINGS

from ..instruments import delta as delta_master
from ..instruments.instrument_discovery import catalogs
from .chains import short_label

log = logging.getLogger("volrix.ticker")

CACHE_SECONDS = 60.0
GROUPS = ("Indices", "Stocks and ETFs", "Futures", "Crypto")
SEARCH_LIMIT = 30
CASH_FO = {"NSE_EQ": "NSE_FO", "BSE_EQ": "BSE_FO"}
_cache: dict[str, Any] = {"at": 0.0, "value": None}
_futures: dict[str, Any] = {"day": None, "map": {}}
_lock = asyncio.Lock()


async def streamed_keys(redis) -> tuple[date | None, list[str]]:
    if redis is None:
        return None, []
    today = datetime.now(IST).date()
    for back in range(store.KEEP_DAYS + 1):
        day = today - timedelta(days=back)
        keys = await store.day_keys(redis, day)
        if keys:
            return day, keys
    return None, []


def _group(segment: str, kind: str) -> str | None:
    if segment.startswith("DELTA"):
        return "Crypto" if kind in ("INDEX", "FUT") else None
    if kind == "INDEX":
        return "Indices"
    if kind == "EQ":
        return "Stocks and ETFs"
    if kind == "FUT":
        return "Futures"
    return None


def _symbol_row(
    key: str, symbol: str, name: str, kind: str, segment: str, expiry: date | None
) -> dict | None:
    group = _group(segment, kind)
    if group is None:
        return None
    label = symbol.removesuffix(" PERP") if segment.startswith("DELTA") else short_label(symbol)
    return {
        "key": key,
        "symbol": symbol,
        "label": label,
        "name": name,
        "type": kind,
        "segment": segment,
        "expiry": expiry.isoformat() if expiry else None,
        "group": group,
    }


def _order(name: str) -> tuple[int, str]:
    known = [*INDEX_UNDERLYINGS, *COMMODITY_UNDERLYINGS, *DELTA_UNDERLYINGS]
    return (known.index(name) if name in known else len(known), name)


def build(keys: list[str], today: date) -> dict[str, Any]:
    wanted = set(keys)
    symbols: list[dict] = []
    pairs: dict[tuple[str, str, date], dict[float, set[str]]] = defaultdict(lambda: defaultdict(set))
    seen: set[str] = set()
    try:
        cat = catalogs.get()
    except Exception as exc:
        log.warning("The instrument master can't be read for the ticker (%s)", type(exc).__name__)
        cat = None
    if cat is not None:
        futures: dict[tuple[str, str], list[tuple[date, str]]] = defaultdict(list)
        for key, segment, name, kind, expiry, strike in cat.derivatives():
            if kind == "FUT" and expiry is not None and expiry >= today:
                futures[(segment, name)].append((expiry, key))
            if key not in wanted:
                continue
            seen.add(key)
            if kind in ("CE", "PE") and strike is not None and expiry is not None and expiry >= today:
                pairs[(segment, name, expiry)][float(strike)].add(kind)
            elif kind == "FUT":
                symbol = f"{name} {expiry:%d %b %Y}".upper() + " FUT" if expiry else name
                row = _symbol_row(key, symbol, name, kind, segment, expiry)
                if row:
                    symbols.append(row)
        _futures.update(day=cat.day, map={k: sorted(v) for k, v in futures.items()})
        cash: dict[str, Any] = {}
        for item in cat.underlyings.values():
            for found in (item.underlying_key, item.key):
                if found and found in wanted and found not in seen:
                    cash.setdefault(found, item)
        for key, item in cash.items():
            seen.add(key)
            kind = "INDEX" if "_INDEX" in key else "EQ"
            row = _symbol_row(key, item.name, item.name, kind, key.split(":")[0], None)
            if row:
                symbols.append(row)
        rest = [k for k in wanted - seen if not k.startswith("DELTA")]
        if rest:
            for key, instrument in cat.get_many(rest).items():
                seen.add(key)
                row = _row_of(instrument)
                if row:
                    symbols.append(row)
    products = delta_master.current()
    for key in sorted(k for k in wanted - seen if k.startswith("DELTA")):
        if key in INDEX_INSTRUMENTS:
            row = _row_of(INDEX_INSTRUMENTS[key])
            if row:
                symbols.append(row)
            continue
        product = products.get(key) if products is not None else None
        if product is None:
            continue
        if product.instrument_type in ("CE", "PE"):
            if product.expiry is not None and product.expiry >= today and product.strike is not None:
                pairs[("DELTA_FO", product.underlying, product.expiry)][float(product.strike)].add(
                    product.instrument_type
                )
        else:
            row = _row_of(product.instrument())
            if row:
                symbols.append(row)
    straddles: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for (segment, name, expiry), strikes in pairs.items():
        both = sum(1 for kinds in strikes.values() if len(kinds) == 2)
        if both:
            straddles[(segment, name)].append({"expiry": expiry.isoformat(), "strikes": both})
    symbols.sort(key=lambda r: (GROUPS.index(r["group"]), *_order(r["name"]), r["expiry"] or "", r["symbol"]))
    return {
        "symbols": symbols,
        "straddles": [
            {"segment": segment, "underlying": name, "expiries": sorted(rows, key=lambda r: r["expiry"])}
            for (segment, name), rows in sorted(
                straddles.items(), key=lambda item: (_order(item[0][1]), item[0][0])
            )
        ],
    }


def _row_of(instrument: Instrument) -> dict | None:
    return _symbol_row(
        instrument.key,
        instrument.display_name or instrument.symbol,
        instrument.name,
        instrument.instrument_type,
        instrument.segment,
        instrument.expiry,
    )


async def universe(redis) -> dict[str, Any]:
    async with _lock:
        if _cache["value"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["value"]
        try:
            day, keys = await streamed_keys(redis)
        except Exception as exc:
            log.warning("Redis isn't reachable for the streamed list (%s)", type(exc).__name__)
            day, keys = None, []
        value = await asyncio.to_thread(build, keys, datetime.now(IST).date())
        value["day"] = day.isoformat() if day else None
        _cache.update(at=time.monotonic(), value=value, keys=frozenset(keys))
        return value


async def streamed_set(redis) -> frozenset[str]:
    await universe(redis)
    return _cache.get("keys") or frozenset()


def _rank(name: str, words: list[str]) -> int | None:
    upper = name.upper()
    if not all(word in upper for word in words):
        return None
    text = " ".join(words)
    return 0 if upper == text else 1 if upper.startswith(text) else 2


def search(q: str, streamed: frozenset[str]) -> list[dict[str, Any]]:
    words = q.upper().split()
    if not words:
        return []
    found: list[tuple[tuple, dict]] = []
    seen: set[str] = set()

    def add(order: tuple, row: dict | None) -> None:
        if row is not None and row["key"] not in seen:
            seen.add(row["key"])
            found.append((order, {**row, "streamed": row["key"] in streamed}))

    try:
        cat = catalogs.get()
    except Exception:
        cat = None
    if cat is not None:
        today = datetime.now(IST).date()
        matches = []
        for item in cat.underlyings.values():
            rank = _rank(item.name, words)
            if rank is not None:
                matches.append((rank, 0 if "_INDEX" in (item.underlying_key or "") else 1, item.name, item))
        matches.sort(key=lambda m: m[:3])
        for rank, index, name, item in matches[: SEARCH_LIMIT * 2]:
            order = (rank, index, *_order(name))
            for key in (item.underlying_key, item.key):
                if key and key.split(":")[0] in ("NSE_INDEX", "BSE_INDEX", "MCX_INDEX", "NSE_EQ", "BSE_EQ"):
                    kind = "INDEX" if "_INDEX" in key else "EQ"
                    add(
                        (*order, 0 if kind == "INDEX" else 1),
                        _symbol_row(key, name, name, kind, key.split(":")[0], None),
                    )
            if _futures["day"] == cat.day:
                segment = CASH_FO.get(item.segment, item.segment)
                for expiry, key in _futures["map"].get((segment, item.name), [])[:2]:
                    if expiry >= today:
                        symbol = f"{name} {expiry:%d %b %Y}".upper() + " FUT"
                        add(
                            (*order, 2, expiry.isoformat()),
                            _symbol_row(key, symbol, name, "FUT", segment, expiry),
                        )
    for instrument in INDEX_INSTRUMENTS.values():
        rank = _rank(f"{instrument.name} {instrument.symbol}", words)
        if rank is not None:
            add((rank, 0, len(INDEX_UNDERLYINGS), instrument.name, 0), _row_of(instrument))
    products = delta_master.current()
    if products is not None:
        for product in products.search(q, 10)[0]:
            if product.instrument_type not in ("CE", "PE"):
                add((1, 1, len(INDEX_UNDERLYINGS), product.underlying, 2), _row_of(product.instrument()))
    found.sort(key=lambda item: (not item[1]["streamed"], item[0]))
    return [row for _, row in found[:SEARCH_LIMIT]]
