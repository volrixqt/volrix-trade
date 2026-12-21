from __future__ import annotations

import asyncio
import json
import logging
import zlib
from datetime import date, datetime
from typing import Any

from core.marketdata import store as live_store
from core.marketdata.history import day_bounds_ms, parse_moment
from core.marketdata.reads import PART_ROOM
from core.scheduling.market_calendar import IST

from ..config.store import DEFAULT_MAX_PAYLOAD
from ..database.store import HistoryStore, SeriesContract, rank_ranges, series_symbol
from .candles import live_days

log = logging.getLogger("volrix.history.read")

CONTINUOUS_ROWS = 60_000
LIVE_ROWS = 2000
SHRINK = 0.97


def continuous_reply(body: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(body, separators=(",", ":")).encode(), 6)


def fitted_reply(rows: list[list[Any]], more: bool, budget: int) -> bytes:
    keep = len(rows)
    data = continuous_reply({"ok": True, "rows": rows, "more": more})
    while len(data) > budget and keep > 1:
        keep = max(1, min(keep - 1, int(keep * budget / len(data) * SHRINK)))
        data = continuous_reply({"ok": True, "rows": rows[-keep:], "more": True})
    if len(data) > budget:
        return continuous_reply({"ok": False, "error": "Reply too large."})
    return data


def _wire(row: dict[str, Any]) -> list[Any]:
    return [row["minute"], row["open"], row["high"], row["low"], row["close"], row["volume"], row["oi"], row["expiry"]]


async def answer_continuous(
    store: HistoryStore | None,
    payload: dict[str, Any],
    max_payload: int = DEFAULT_MAX_PAYLOAD,
    redis=None,
    today: date | None = None,
) -> bytes:
    try:
        segment = str(payload["segment"]).strip().upper()
        name = str(payload["name"]).strip().upper()
        rank = payload.get("rank", 1)
        if isinstance(rank, bool) or not isinstance(rank, int) or not 1 <= rank <= 3:
            raise ValueError("rank must be 1, 2 or 3.")
        low = parse_moment(payload.get("start"), False)
        high = parse_moment(payload.get("end"), True)
        if not segment or not name:
            raise ValueError("Give a segment and an underlying.")
    except (KeyError, TypeError, ValueError) as exc:
        return continuous_reply({"ok": False, "error": str(exc) or "Bad request."})
    found: list[dict[str, Any]] = []
    if store is not None:
        since, contracts, history = await asyncio.to_thread(
            store.continuous, segment, name, rank, low, high, CONTINUOUS_ROWS, today
        )
        found = await with_live(redis, since, contracts, rank, history, low, high, CONTINUOUS_ROWS, today)
    rows = [_wire(r) for r in found]
    budget = max(1, (max_payload or DEFAULT_MAX_PAYLOAD) - PART_ROOM)
    return await asyncio.to_thread(fitted_reply, rows, len(rows) >= CONTINUOUS_ROWS, budget)


def _live(candle) -> dict[str, Any]:
    item = candle.to_dict()
    return {
        "minute": item["minute"],
        "open": item["open"],
        "high": item["high"],
        "low": item["low"],
        "close": item["close"],
        "volume": item["volume"],
        "oi": item["oi"],
        "source": item["source"],
        "live": True,
        "backfilled": bool(item.get("backfilled")),
        "greeks": None,
    }


async def redis_candles(
    redis, key: str, days: list[date], start: int | None, end: int | None
) -> list[dict[str, Any]]:
    found: dict[int, Any] = {}
    for day in days:
        for candle in await live_store.closed(redis, key, day, LIVE_ROWS):
            found[candle.minute] = candle
    rows = [found[m] for m in sorted(found) if (start is None or m >= start) and (end is None or m <= end)]
    return [_live(c) for c in rows]


def live_contracts(
    since: date | None, contracts: dict[date, SeriesContract], rank: int, today: date | None = None
) -> list[tuple[SeriesContract, list[date]]]:
    if since is None or not contracts:
        return []
    out: dict[date, list[date]] = {}
    for day in live_days(None, today):
        if day < since:
            continue
        found = rank_ranges(contracts, rank, day, day)
        if not found:
            continue
        contract = contracts[found[0][2]]
        if contract.key is None or (contract.end_day is not None and day <= contract.end_day):
            continue
        out.setdefault(contract.expiry, []).append(day)
    return [(contracts[expiry], days) for expiry, days in out.items()]


async def with_live(
    redis,
    since: date | None,
    contracts: dict[date, SeriesContract],
    rank: int,
    history: list[dict[str, Any]],
    low: int | None,
    high: int | None,
    limit: int,
    today: date | None = None,
) -> list[dict[str, Any]]:
    if high is not None and history and history[-1]["minute"] > high:
        history = [row for row in history if row["minute"] <= high]
    live: list[dict[str, Any]] = []
    if redis is not None:
        for contract, days in live_contracts(since, contracts, rank, today):
            if high is not None and high < day_bounds_ms(days[0], days[0])[0]:
                continue
            try:
                rows = await redis_candles(redis, contract.key, days, low, high)
            except Exception as exc:
                log.warning("Redis isn't reachable for candles (%s)", type(exc).__name__)
                break
            extra = {"expiry": contract.expiry.isoformat(), "key": contract.key}
            live += [{**row, **extra} for row in rows]
    if not live:
        return history[-limit:]
    seen = {row["minute"] for row in history}
    merged = history + [row for row in live if row["minute"] not in seen]
    merged.sort(key=lambda row: row["minute"])
    return merged[-limit:]


async def continuous_view(store: HistoryStore | None, redis, args: dict[str, Any]) -> dict[str, Any]:
    name, segment, rank = str(args["underlying"]), str(args["segment"]), int(args["rank"])
    low, high, limit = args.get("low"), args.get("high"), int(args["limit"])
    since, contracts, history = None, {}, []
    if store is not None:
        since, contracts, history = await asyncio.to_thread(
            store.continuous, segment, name, rank, low, high, limit
        )
    merged = await with_live(redis, since, contracts, rank, history, low, high, limit, datetime.now(IST).date())
    return {
        "underlying": name,
        "segment": segment,
        "rank": rank,
        "symbol": series_symbol(name, rank),
        "since": since.isoformat() if since else None,
        "candles": [{**row, "greeks": None} for row in merged],
    }
