from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from core.catalog.instrument_catalog import Invalid, NotFound
from core.marketdata import store
from core.marketdata.codec import decode_candles
from core.marketdata.history import day_bounds_ms
from core.marketdata.ticks import split_key
from core.scheduling.market_calendar import IST
from core.streams import COMMODITY_UNDERLYINGS, INDEX_UNDERLYINGS
from core.streams.delta import INDEX_INSTRUMENTS, index_key
from core.streams.delta import UNDERLYINGS as DELTA_UNDERLYINGS
from core.streams.delta import options as delta_options

from ..history.reads import quietly
from ..instruments import delta as delta_master
from ..instruments.instrument_discovery import catalogs
from .atm import Quote, StraddleChain

log = logging.getLogger("volrix.ticker")

DELTA_FO = "DELTA_FO"
NEAREST = "nearest"
STRADDLE_SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO", DELTA_FO)
STORED_DAYS = 10
FUTURE_NAME = re.compile(r"^(?P<name>.+?) \d{2} (?P<month>[A-Z]{3}) \d{4} FUT$")


class ChainError(LookupError):
    pass


def short_label(symbol: str) -> str:
    found = FUTURE_NAME.match(symbol.strip())
    return f"{found['name']} {found['month']} FUT" if found else symbol.strip()


def straddle_id(segment: str, name: str, expiry: str) -> str:
    return f"{segment}|{name}|{expiry}"


def parse_straddle_id(text: str) -> tuple[str, str, str]:
    parts = text.strip().split("|")
    if len(parts) != 3:
        raise ValueError(text)
    segment, name, expiry = (part.strip().upper() for part in parts)
    if segment not in STRADDLE_SEGMENTS or not name:
        raise ValueError(text)
    expiry = expiry.lower()
    if expiry != NEAREST:
        date.fromisoformat(expiry)
    return segment, name, expiry


def _delta_chain(name: str, expiry: str) -> StraddleChain:
    products = delta_master.current()
    if products is None:
        raise ChainError("Delta Exchange's contract list isn't downloaded yet.")
    by_day: dict[date, list] = {}
    for items in delta_options(products, name, datetime.now(UTC)).values():
        for product in items:
            if product.expiry is not None:
                by_day.setdefault(product.expiry, []).append(product)
    if not by_day:
        raise ChainError(f"{name} has no open option expiry on Delta Exchange.")
    day = min(by_day) if expiry == NEAREST else date.fromisoformat(expiry)
    if day not in by_day:
        raise ChainError(f"{name} has no Delta Exchange options expiring on {day.isoformat()}.")
    legs: dict[float, tuple[str | None, str | None]] = {}
    for product in by_day[day]:
        if product.strike is None:
            continue
        strike = float(product.strike)
        ce, pe = legs.get(strike, (None, None))
        if product.instrument_type == "CE":
            ce = product.key
        else:
            pe = product.key
        legs[strike] = (ce, pe)
    spot = index_key(name) if name in DELTA_UNDERLYINGS else None
    return StraddleChain(DELTA_FO, name, day, legs, spot)


def _spot_key(cat, segment: str, name: str, expiry: date) -> str | None:
    try:
        item = cat.underlying(name, segment)
    except (NotFound, Invalid):
        return None
    if item.underlying_key:
        return item.underlying_key
    try:
        futures = cat.futures(name, segment)
    except (NotFound, Invalid):
        return item.key
    later = [f for f in futures if f.expiry is not None and f.expiry >= expiry]
    found = later[0] if later else (futures[0] if futures else None)
    return found.key if found is not None else item.key


def resolve_chain(segment: str, name: str, expiry: str) -> StraddleChain:
    if segment == DELTA_FO:
        return _delta_chain(name, expiry)
    try:
        cat = catalogs.get()
        chain = cat.chain(name, expiry, segment)
    except (NotFound, Invalid) as exc:
        raise ChainError(getattr(exc, "message", str(exc))) from None
    except Exception as exc:
        raise ChainError(f"The instrument list can't be read ({type(exc).__name__}).") from None
    legs = {
        float(row.strike): (row.ce.key if row.ce else None, row.pe.key if row.pe else None)
        for row in chain.rows
    }
    day = chain.expiry.expiry
    return StraddleChain(
        chain.segment, chain.underlying, day, legs, _spot_key(cat, chain.segment, chain.underlying, day)
    )


def instrument_names(keys: Iterable[str]) -> dict[str, dict[str, str | None]]:
    out: dict[str, dict[str, str | None]] = {}
    try:
        cat = catalogs.get()
    except Exception:
        cat = None
    products = delta_master.current()
    for key in keys:
        found = None
        if key.startswith(f"{DELTA_FO}:") and products is not None:
            product = products.get(key)
            found = product.instrument() if product is not None else None
        elif key.startswith("DELTA_INDEX:"):
            found = INDEX_INSTRUMENTS.get(key)
        elif cat is not None:
            try:
                found = cat.get(key)
            except Exception:
                found = None
        if found is not None:
            symbol = found.display_name or found.symbol
            out[key] = {
                "symbol": symbol,
                "name": found.name,
                "type": found.instrument_type,
                "expiry": found.expiry.isoformat() if found.expiry else None,
            }
    return out


def _days(today: date) -> list[date]:
    return [today - timedelta(days=n) for n in range(store.KEEP_DAYS + 1)]


async def _latest_on(redis, day: date, keys: list[str]) -> dict[str, Quote]:
    if not keys:
        return {}
    pipe = redis.pipeline(transaction=False)
    for key in keys:
        pipe.zrevrange(store.bar_key(day, key), 0, 0)
    out = {}
    for key, rows in zip(keys, await pipe.execute(), strict=True):
        if rows:
            candle = decode_candles(rows[0])[0]
            out[key] = Quote(candle.close / 100, candle.minute + 59_999)
    return out


async def latest_quotes(redis, keys: Iterable[str], same_day: bool = False) -> dict[str, Quote]:
    wanted = sorted(set(keys))
    if redis is None or not wanted:
        return {}
    found: dict[str, Quote] = {}
    try:
        for day in _days(datetime.now(IST).date()):
            missing = [k for k in wanted if k not in found]
            if not missing:
                break
            quotes = await _latest_on(redis, day, missing)
            found.update(quotes)
            if same_day and quotes:
                break
    except Exception as exc:
        log.warning("Redis isn't reachable for ticker prices (%s)", type(exc).__name__)
    return found


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def _since_ms(days: int) -> int:
    day = datetime.now(IST).date() - timedelta(days=days)
    return day_bounds_ms(day, day)[0]


def _session(quote: Quote) -> date:
    return datetime.fromtimestamp(quote.ts / 1000, IST).date()


async def stored_quotes(app, keys: Iterable[str], same_day: bool = False) -> dict[str, Quote]:
    wanted = sorted(set(keys))
    if not wanted:
        return {}
    asked = {"keys": wanted, "since": _since_ms(STORED_DAYS), "until": _now_ms()}
    reply = await quietly(app, "last_stored", asked)
    if reply is None:
        return {}
    found = {key: Quote(float(close), int(minute) + 59_999) for key, minute, close in reply.get("rows") or []}
    if same_day and found:
        last = max(_session(q) for q in found.values())
        found = {k: q for k, q in found.items() if _session(q) == last}
    return found


async def last_quotes(app, redis, keys: Iterable[str], same_day: bool = False) -> dict[str, Quote]:
    wanted = set(keys)
    found = await latest_quotes(redis, wanted, same_day)
    if same_day and found:
        return found
    found.update(await stored_quotes(app, wanted - found.keys(), same_day))
    return found


async def previous_closes(app, redis, latest: dict[str, Quote]) -> dict[str, float]:
    out: dict[str, float] = {}
    by_day: dict[date, list[str]] = {}
    for key, quote in latest.items():
        by_day.setdefault(datetime.fromtimestamp(quote.ts / 1000, IST).date(), []).append(key)
    for session, keys in by_day.items():
        out.update(await closes_before(app, redis, session, keys))
    return out


async def closes_before(app, redis, session: date, keys: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    missing = list(keys)
    if redis is not None:
        try:
            for back in range(1, store.KEEP_DAYS + 1):
                if not missing:
                    break
                quotes = await _latest_on(redis, session - timedelta(days=back), missing)
                out.update({k: q.price for k, q in quotes.items()})
                missing = [k for k in missing if k not in out]
        except Exception as exc:
            log.warning("Redis isn't reachable for previous closes (%s)", type(exc).__name__)
    if not missing:
        return out
    end = day_bounds_ms(session, session)[0] - 1
    reply = await quietly(app, "closes_before", {"keys": missing, "end": end})
    if reply is not None:
        out.update({str(k): float(v) for k, v in (reply.get("closes") or {}).items()})
    return out


def _open_of(value, close) -> float | None:
    value = value if value is not None else close
    return float(value) if value is not None else None


async def stored_straddle_open(app, chain: StraddleChain) -> float | None:
    args = {
        "segment": chain.segment,
        "name": chain.name,
        "expiry": chain.expiry.isoformat(),
        "since": _since_ms(STORED_DAYS),
        "until": _now_ms(),
    }
    reply = await quietly(app, "straddle_open", args)
    found = reply.get("open") if reply is not None else None
    return float(found) if found is not None else None


async def straddle_open(app, redis, chain: StraddleChain) -> float | None:
    found = await _redis_straddle_open(redis, chain)
    return found if found is not None else await stored_straddle_open(app, chain)


async def _redis_straddle_open(redis, chain: StraddleChain) -> float | None:
    if redis is None:
        return None
    try:
        for day in _days(datetime.now(IST).date()):
            rows = await redis.zrange(store.straddle_key(day, chain.segment, chain.name, chain.expiry), 0, 0)
            if rows:
                row = json.loads(rows[0])
                return _open_of(row.get("open"), row.get("close"))
    except Exception as exc:
        log.warning("Redis isn't reachable for straddle rows (%s)", type(exc).__name__)
    return None


def default_symbols(streamed: list[dict]) -> list[dict[str, str]]:
    indices, futures, crypto = [], {}, []
    names = instrument_names(item["key"] for item in streamed)
    for item in streamed:
        key = str(item.get("key") or "")
        symbol = str(item.get("symbol") or key)
        try:
            segment, _ = split_key(key)
        except ValueError:
            continue
        info = names.get(key, {})
        if segment in ("NSE_INDEX", "BSE_INDEX", "MCX_INDEX"):
            indices.append({"key": key, "label": symbol})
        elif segment == "MCX_FO" and info.get("type") == "FUT" and info.get("name") in COMMODITY_UNDERLYINGS:
            held = futures.get(info["name"])
            if held is None or (info.get("expiry") or "") < held[0]:
                futures[info["name"]] = (info.get("expiry") or "", {"key": key, "label": short_label(symbol)})
        elif segment == DELTA_FO and symbol.upper().startswith("BTC") and symbol.upper().endswith("PERP"):
            crypto.append({"key": key, "label": symbol.removesuffix(" PERP")})
    indices.sort(key=lambda s: ("VIX" in s["label"].upper(), not s["key"].startswith("NSE"), s["key"]))
    commodities = [futures[name][1] for name in COMMODITY_UNDERLYINGS if name in futures][:4]
    return [*indices, *commodities, *crypto[:1]]


def default_straddles(available: list[dict[str, str]]) -> list[dict[str, str]]:
    out, seen = [], set()
    for row in available:
        if row["underlying"] in INDEX_UNDERLYINGS and row["underlying"] not in seen:
            seen.add(row["underlying"])
            out.append({"segment": row["segment"], "underlying": row["underlying"], "expiry": NEAREST})
    return out[:3]
