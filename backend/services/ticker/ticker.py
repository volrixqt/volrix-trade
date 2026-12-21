from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from fastapi import Query, Request
from fastapi.responses import StreamingResponse

from core.catalog.instrument_catalog import NotFound
from core.marketdata.ticks import split_key
from core.streams import always_on_instruments

from ...database.session import Db
from ...database.updates import load_setting, save_setting
from ...exceptions.errors import FieldErrors
from ...nats.ticker import _streamed
from ...schemas.ticker import MAX_STRADDLES, MAX_SYMBOLS, ItemIn, TickerIn
from ..instruments.instrument_discovery import catalogs
from . import atm, chains, universe
from .atm import StraddleChain, pick
from .hub import hub_of

log = logging.getLogger("volrix.ticker")

SETTING_KEY = "dashboard_ticker"
STREAM_SECONDS = 0.4
HEARTBEAT_SECONDS = 10.0
FALLBACK_INDICES = ("NIFTY", "SENSEX")


def _items_of(body: TickerIn) -> list[ItemIn]:
    if body.items:
        return body.items
    return [ItemIn(kind="symbol", key=s.key, label=s.label) for s in body.symbols] + [
        ItemIn(kind="straddle", segment=s.segment, underlying=s.underlying, expiry=s.expiry)
        for s in body.straddles
    ]


def _clean(body: TickerIn) -> dict[str, Any]:
    errors: dict[str, str] = {}
    items: list[dict[str, str]] = []
    keys: set[str] = set()
    taken: set[tuple[str, str, str]] = set()
    for n, item in enumerate(_items_of(body)):
        if item.kind == "symbol":
            key = item.key.strip().upper()
            try:
                split_key(key)
            except ValueError:
                errors[f"items.{n}.key"] = "Use an instrument key like NSE_INDEX:26000."
                continue
            if key not in keys:
                keys.add(key)
                items.append({"kind": "symbol", "key": key, "label": item.label.strip() or key})
            continue
        try:
            segment, name, expiry = chains.parse_straddle_id(
                chains.straddle_id(item.segment, item.underlying, item.expiry)
            )
        except ValueError:
            errors[f"items.{n}"] = (
                "Give a segment (NSE_FO, BSE_FO, MCX_FO or DELTA_FO), an underlying and an expiry."
            )
            continue
        if (segment, name, expiry) not in taken:
            taken.add((segment, name, expiry))
            items.append({"kind": "straddle", "segment": segment, "underlying": name, "expiry": expiry})
    if len(keys) > MAX_SYMBOLS:
        errors["items"] = f"At most {MAX_SYMBOLS} symbols."
    elif len(taken) > MAX_STRADDLES:
        errors["items"] = f"At most {MAX_STRADDLES} straddles."
    if errors:
        raise FieldErrors(errors)
    return _shape(items)


def _shape(items: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "items": items,
        "symbols": [{"key": i["key"], "label": i["label"]} for i in items if i["kind"] == "symbol"],
        "straddles": [
            {"segment": i["segment"], "underlying": i["underlying"], "expiry": i["expiry"]}
            for i in items
            if i["kind"] == "straddle"
        ],
    }


def _fallback_symbols() -> list[dict[str, str]]:
    try:
        cat = catalogs.get()
    except Exception:
        return []
    out = []
    for name in FALLBACK_INDICES:
        try:
            item = cat.underlying(name)
        except NotFound:
            continue
        if item.underlying_key:
            out.append({"key": item.underlying_key, "label": name})
    out += [
        {"key": i.key, "label": i.display_name or i.symbol}
        for i in always_on_instruments(cat)
        if "VIX" in i.name
    ]
    return out


async def _defaults(request: Request) -> dict[str, Any]:
    streamed = await _streamed(request)
    symbols = chains.default_symbols(streamed) if streamed else []
    if not symbols:
        symbols = await asyncio.to_thread(_fallback_symbols)
    found = await universe.universe(getattr(request.app.state, "redis", None))
    available = [
        {"segment": item["segment"], "underlying": item["underlying"], "expiry": row["expiry"]}
        for item in found["straddles"]
        for row in item["expiries"]
    ]
    straddles = chains.default_straddles(available)
    if not straddles:
        straddles = [{"segment": "NSE_FO", "underlying": "NIFTY", "expiry": chains.NEAREST}]
    items = [{"kind": "symbol", **s} for s in symbols[:MAX_SYMBOLS]] + [
        {"kind": "straddle", **s} for s in straddles
    ]
    return _shape(items)


async def read_ticker(request: Request, db: Db) -> dict[str, Any]:
    stored = await load_setting(db, SETTING_KEY)
    await db.commit()
    if stored:
        try:
            return {**_clean(TickerIn.model_validate(stored)), "saved": True}
        except Exception:
            log.warning("The saved ticker settings are unreadable; using the defaults")
    return {**await _defaults(request), "saved": False}


async def save_ticker(body: TickerIn, db: Db) -> dict[str, Any]:
    value = _clean(body)
    await save_setting(db, SETTING_KEY, {"items": value["items"]})
    await db.commit()
    return {**value, "saved": True}


async def reset_ticker(request: Request, db: Db) -> dict[str, Any]:
    await save_setting(db, SETTING_KEY, {})
    await db.commit()
    return {**await _defaults(request), "saved": False}


async def list_straddles(request: Request) -> dict[str, Any]:
    found = await universe.universe(getattr(request.app.state, "redis", None))
    rows = [
        {"segment": item["segment"], "underlying": item["underlying"], "expiry": row["expiry"]}
        for item in found["straddles"]
        for row in item["expiries"]
    ]
    return {"straddles": rows}


async def streamed_universe(request: Request) -> dict[str, Any]:
    return await universe.universe(getattr(request.app.state, "redis", None))


async def search_symbols(request: Request, q: str = Query("", max_length=80)) -> dict[str, Any]:
    if not q.strip():
        return {"results": []}
    streamed = await universe.streamed_set(getattr(request.app.state, "redis", None))
    return {"results": await asyncio.to_thread(universe.search, q, streamed)}


def _keys(text: str) -> list[str]:
    out: list[str] = []
    for part in text.split(","):
        key = part.strip().upper()
        if not key:
            continue
        try:
            split_key(key)
        except ValueError:
            raise FieldErrors({"symbols": f"{key} isn't an instrument key."}) from None
        if key not in out:
            out.append(key)
    if len(out) > MAX_SYMBOLS:
        raise FieldErrors({"symbols": f"At most {MAX_SYMBOLS} symbols."})
    return out


def _straddle_ids(text: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for part in text.split(","):
        if not part.strip():
            continue
        try:
            spec = chains.parse_straddle_id(part)
        except ValueError:
            raise FieldErrors({"straddles": f"{part.strip()} isn't SEGMENT|UNDERLYING|EXPIRY."}) from None
        if spec not in out:
            out.append(spec)
    if len(out) > MAX_STRADDLES:
        raise FieldErrors({"straddles": f"At most {MAX_STRADDLES} straddles."})
    return out


def _straddle_state(chain: StraddleChain, last) -> dict[str, Any]:
    spot = last.get(chain.spot_key) if chain.spot_key else None
    found = pick(chain, last) or {}
    return {**found, "spot": spot.price if spot else None}


async def stream(
    request: Request,
    symbols: str = Query("", max_length=1200),
    straddles: str = Query("", max_length=600),
) -> StreamingResponse:
    keys = _keys(symbols)
    specs = _straddle_ids(straddles)
    app = request.app
    redis = getattr(app.state, "redis", None)
    hub = hub_of(app)

    resolved: dict[str, StraddleChain] = {}
    head: dict[str, dict[str, Any]] = {}
    for segment, name, expiry in specs:
        sid = chains.straddle_id(segment, name, expiry)
        try:
            chain = await asyncio.to_thread(chains.resolve_chain, segment, name, expiry)
        except chains.ChainError as exc:
            head[sid] = {"segment": segment, "underlying": name, "error": str(exc)}
            continue
        resolved[sid] = chain
        head[sid] = {
            "segment": chain.segment,
            "underlying": chain.name,
            "expiry": chain.expiry.isoformat(),
            "spot_key": chain.spot_key,
            "strikes": len(chain.legs),
        }

    spots = {c.spot_key for c in resolved.values() if c.spot_key}
    plain = set(keys) | spots
    quotes = await chains.last_quotes(app, redis, plain)
    chain_keys = {k for c in resolved.values() for k in c.keys} - plain
    legs = await chains.last_quotes(app, redis, chain_keys, same_day=True)
    known = {**legs, **quotes}
    scoped = {sid: atm.scope(chain, atm.centre(chain, known)) for sid, chain in resolved.items()}

    def wanted() -> set[str]:
        return plain | {k for c in scoped.values() for k in c.keys}

    watcher = await hub.watch(wanted())
    try:
        hub.prime(known)
        closes = await chains.previous_closes(app, redis, quotes)
        names = await asyncio.to_thread(chains.instrument_names, plain)
        for sid, chain in resolved.items():
            head[sid]["open"] = await chains.straddle_open(app, redis, chain)
            head[sid]["spot_prev_close"] = closes.get(chain.spot_key) if chain.spot_key else None
    except BaseException:
        await hub.unwatch(watcher)
        raise

    async def follow(states: dict[str, dict[str, Any]]) -> None:
        before = wanted()
        for sid, chain in resolved.items():
            scoped[sid] = atm.rescope(chain, scoped[sid], states.get(sid, {}).get("strike"))
        now = wanted()
        if now == before:
            return
        await hub.change(watcher, now)
        hub.prime(await chains.last_quotes(app, redis, now - before, same_day=True))

    def frame(event: str, data: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"

    def symbol_state() -> dict[str, dict[str, Any]]:
        out = {}
        for key in keys:
            quote = hub.last.get(key)
            if quote is not None:
                out[key] = {"price": quote.price, "ts": quote.ts}
        return out

    async def events():
        try:
            last = hub.last
            sent_symbols = symbol_state()
            sent_straddles = {sid: _straddle_state(chain, last) for sid, chain in scoped.items()}
            yield frame(
                "snapshot",
                {
                    "connected": hub.connected,
                    "symbols": {
                        key: {
                            **sent_symbols.get(key, {"price": None, "ts": None}),
                            "prev_close": closes.get(key),
                            **(names.get(key) or {}),
                        }
                        for key in keys
                    },
                    "straddles": {sid: {**head[sid], **sent_straddles.get(sid, {})} for sid in head},
                },
            )
            beat = time.monotonic()
            while not await request.is_disconnected():
                await asyncio.sleep(STREAM_SECONDS)
                await hub.keep()
                changed_symbols = {
                    key: value for key, value in symbol_state().items() if sent_symbols.get(key) != value
                }
                changed_straddles = {}
                for sid, chain in scoped.items():
                    state = _straddle_state(chain, hub.last)
                    if state != sent_straddles.get(sid):
                        changed_straddles[sid] = state
                        sent_straddles[sid] = state
                await follow(sent_straddles)
                sent_symbols.update(changed_symbols)
                now = time.monotonic()
                if changed_symbols or changed_straddles or now - beat >= HEARTBEAT_SECONDS:
                    beat = now
                    yield frame(
                        "ticks",
                        {
                            "connected": hub.connected,
                            "symbols": changed_symbols,
                            "straddles": changed_straddles,
                            "at": int(time.time() * 1000),
                        },
                    )
        finally:
            await hub.unwatch(watcher)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
