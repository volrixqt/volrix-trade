from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from core.marketdata import store as live_store
from core.marketdata.codec import decode_candles, decode_greeks
from core.marketdata.history import OPTION, day_start_ms, parse_moment
from core.marketdata.reads import MAX_KEYS, MAX_ROWS, encode_reply
from core.marketdata.ticks import Candle, GreekRow, rupees, split_key
from core.scheduling.market_calendar import IST

from ..config.store import DEFAULT_MAX_PAYLOAD
from ..database.files import catalog
from ..database.store import HistoryStore

log = logging.getLogger("volrix.history.read")

PAYLOAD_ROOM = 4096
ROWS_ON_THE_LOOP = 2000


@dataclass
class Series:
    key: str
    option: bool = False
    through: date | None = None
    candles: list[Candle] = field(default_factory=list)
    live_minutes: set[int] = field(default_factory=set)
    greeks: dict[int, GreekRow] = field(default_factory=dict)

    @property
    def live(self) -> int:
        return len(self.live_minutes)

    @property
    def stored(self) -> int:
        return len(self.candles) - self.live

    def merge(self, history: list[Candle], recent: list[Candle], limit: int, newest: bool) -> bool:
        if history and recent and recent[0].minute <= history[-1].minute:
            known = {c.minute for c in history}
            recent = [c for c in recent if c.minute not in known]
            whole = sorted(history + recent, key=lambda c: c.minute)
        else:
            whole = history + recent
        self.candles = whole[-limit:] if newest else whole[:limit]
        if recent and self.candles:
            first, last = self.candles[0].minute, self.candles[-1].minute
            self.live_minutes = {c.minute for c in recent if first <= c.minute <= last}
        return len(whole) > limit


@dataclass
class Read:
    series: list[Series]
    next: tuple[str, int] | None = None


def live_days(through: date | None, today: date | None = None) -> list[date]:
    today = today or datetime.now(IST).date()
    days = [today - timedelta(days=n) for n in range(live_store.KEEP_DAYS, -1, -1)]
    return [d for d in days if through is None or d > through]


def options_of(keys: list[str]) -> dict[str, bool]:
    try:
        found = catalog().get_many(keys)
    except Exception:
        return {key: False for key in keys}
    return {key: key in found and found[key].instrument_type in ("CE", "PE") for key in keys}


def stored_candle(row: tuple) -> Candle:
    key, minute, o, h, lo, c, volume, oi, source = row
    return Candle(
        key,
        int(minute),
        int(o),
        int(h),
        int(lo),
        int(c),
        int(volume or 0),
        None if oi is None else int(oi),
        0,
        source or "",
        True,
    )


def stored_greek(row: tuple) -> GreekRow:
    key, minute, iv, delta, gamma, theta, vega, forward, tte, model, source = row
    nan = float("nan")
    return GreekRow(
        key,
        int(minute),
        *(nan if v is None else float(v) for v in (iv, delta, gamma, theta, vega, forward, tte)),
        int(model or 0),
        int(source or 0),
    )


async def _redis_candles(redis, wanted: list[tuple[str, list[date], int | None, int | None]]) -> dict:
    pipe = redis.pipeline(transaction=False)
    order: list[str] = []
    for key, days, low, high in wanted:
        for day in days:
            pipe.zrangebyscore(
                live_store.bar_key(day, key), "-inf" if low is None else low, "+inf" if high is None else high
            )
            order.append(key)
    if not order:
        return {}
    found: dict[str, dict[int, Candle]] = {}
    for key, rows in zip(order, await pipe.execute(), strict=True):
        minutes = found.setdefault(key, {})
        for payload in rows or ():
            for candle in decode_candles(payload):
                minutes[candle.minute] = candle
    return {key: [minutes[m] for m in sorted(minutes)] for key, minutes in found.items()}


async def _live_greeks(redis, items: list[Series]) -> None:
    pipe = redis.pipeline(transaction=False)
    order: list[Series] = []
    for series in items:
        by_day: dict[date, list[int]] = {}
        for minute in sorted(series.live_minutes):
            by_day.setdefault(live_store.candle_day(minute), []).append(minute)
        for day, minutes in by_day.items():
            pipe.zrangebyscore(live_store.greeks_key(day, series.key), minutes[0], minutes[-1])
            order.append(series)
    if not order:
        return
    for series, rows in zip(order, await pipe.execute(), strict=True):
        for payload in rows or ():
            for row in decode_greeks(payload):
                if row.minute in series.live_minutes:
                    series.greeks[row.minute] = row


async def _stored_greeks(store: HistoryStore, items: list[Series]) -> None:
    items = [s for s in items if s.stored]
    if not items:
        return
    first = min(s.candles[0].minute for s in items)
    last = max(s.candles[-1].minute for s in items)
    by_key = {s.key: s for s in items}
    wanted = {s.key: {c.minute for c in s.candles} - s.live_minutes for s in items}
    for row in await asyncio.to_thread(store.read_greeks, list(by_key), first, last):
        greek = stored_greek(row)
        if greek.minute in wanted[greek.key]:
            by_key[greek.key].greeks[greek.minute] = greek


def _floor(*values: int | None) -> int | None:
    known = [v for v in values if v is not None]
    return max(known) if known else None


async def read(
    store: HistoryStore | None,
    redis,
    keys: list[str],
    low: int | None,
    high: int | None,
    *,
    limit: int,
    newest: bool = False,
    after: tuple[str, int] | None = None,
    greeks: bool = True,
    today: date | None = None,
) -> Read:
    keys = list(dict.fromkeys(keys))
    if not newest:
        keys = sorted(keys)
        if after is not None:
            keys = [k for k in keys if k >= after[0]]
    metas: dict[str, dict[str, Any]] = {}
    rows: list[tuple] = []
    if store is not None and keys:
        metas = await asyncio.to_thread(store.instruments_of, keys)
        stored_keys = [k for k in keys if metas.get(k, {}).get("rows")]
        if stored_keys:
            rows = await asyncio.to_thread(
                store.read_candles,
                stored_keys,
                low,
                high,
                limit if newest else limit + 1,
                newest,
                None if newest else after,
            )
    truncated = not newest and len(rows) > limit
    stored: dict[str, list[Candle]] = {}
    for row in rows if newest else rows[:limit]:
        stored.setdefault(row[0], []).append(stored_candle(row))
    if truncated:
        reach = rows[limit - 1][0]
        keys = [k for k in keys if k <= reach]
    unknown = [k for k in keys if k not in metas]
    options = await asyncio.to_thread(options_of, unknown) if unknown else {}
    series: dict[str, Series] = {}
    wanted: list[tuple[str, list[date], int | None, int | None]] = []
    for key in keys:
        meta = metas.get(key)
        option = meta["kind"] == OPTION if meta is not None else options[key]
        through = date.fromisoformat(meta["end_day"]) if meta and meta["end_day"] else None
        series[key] = Series(key, option=option, through=through)
        days = live_days(through, today)
        if days and (high is None or high >= day_start_ms(days[0])):
            cursor = after[1] + 1 if after is not None and key == after[0] and not newest else None
            wanted.append((key, days, _floor(low, cursor), high))
    live: dict[str, list[Candle]] = {}
    if redis is not None and wanted:
        try:
            live = await _redis_candles(redis, wanted)
        except Exception as exc:
            log.warning("Redis isn't reachable for candles (%s)", type(exc).__name__)
    out: list[Series] = []
    following = None
    budget = limit
    for index, key in enumerate(keys):
        item = series[key]
        more = item.merge(stored.get(key, []), live.get(key, []), budget, newest)
        out.append(item)
        if newest:
            continue
        budget -= len(item.candles)
        if budget <= 0:
            if more or index + 1 < len(keys) or truncated:
                following = (key, item.candles[-1].minute)
            break
    if greeks:
        priced = [s for s in out if s.option and s.candles]
        if store is not None:
            await _stored_greeks(store, priced)
        if redis is not None and any(s.live for s in priced):
            try:
                await _live_greeks(redis, [s for s in priced if s.live])
            except Exception as exc:
                log.warning("Redis isn't reachable for Greeks (%s)", type(exc).__name__)
    return Read(out, following)


def parse_request(payload: dict[str, Any]) -> tuple[list[str], int | None, int | None, tuple | None, int]:
    raw = payload.get("keys")
    if not isinstance(raw, list) or not raw:
        raise ValueError("Give keys, a list of instrument keys.")
    if len(raw) > MAX_KEYS:
        raise ValueError(f"At most {MAX_KEYS} keys per request.")
    keys = []
    for item in raw:
        key = str(item).strip().upper()
        split_key(key)
        keys.append(key)
    low = parse_moment(payload.get("start"), False)
    if low is None:
        raise ValueError("Give start, a date like 2026-11-19 or epoch milliseconds.")
    high = parse_moment(payload.get("end"), True)
    if high is not None and low > high:
        raise ValueError("The start must not be after the end.")
    after = payload.get("after")
    if after is not None:
        if not isinstance(after, list) or len(after) != 2:
            raise ValueError("after is [key, minute].")
        after = (str(after[0]).strip().upper(), int(after[1]))
    limit = payload.get("limit")
    limit = MAX_ROWS if limit is None else int(limit)
    if not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"limit is 1 to {MAX_ROWS}.")
    return keys, low, high, after, limit


def _reply(result: Read, size: int | None = None) -> tuple[dict[str, Any], list[Candle], list[GreekRow]]:
    candles: list[Candle] = []
    greeks: list[GreekRow] = []
    stored = live = 0
    through: dict[str, str | None] = {}
    following = result.next
    for item in result.series:
        if size is not None and len(candles) >= size:
            break
        take = item.candles if size is None else item.candles[: size - len(candles)]
        through[item.key] = item.through.isoformat() if item.through else None
        candles += take
        recent = (
            item.live if len(take) == len(item.candles) else sum(c.minute in item.live_minutes for c in take)
        )
        stored += len(take) - recent
        live += recent
        greeks += [item.greeks[c.minute] for c in take if c.minute in item.greeks]
    if size is not None and candles:
        following = (candles[-1].key, candles[-1].minute)
    meta = {
        "ok": True,
        "next": list(following) if following else None,
        "rows": len(candles),
        "stored": stored,
        "live": live,
        "greeks": len(greeks),
        "through": through,
    }
    return meta, candles, greeks


def encode_read(result: Read, max_payload: int) -> bytes:
    meta, candles, greeks = _reply(result)
    data = encode_reply(meta, candles, greeks)
    size = len(candles)
    while len(data) > max_payload - PAYLOAD_ROOM and size > 1:
        size //= 2
        data = encode_reply(*_reply(result, size))
    return data


async def answer(
    store: HistoryStore | None, redis, payload: dict[str, Any], max_payload: int = DEFAULT_MAX_PAYLOAD
) -> bytes:
    try:
        keys, low, high, after, limit = parse_request(payload)
    except (TypeError, ValueError) as exc:
        return encode_reply({"ok": False, "error": str(exc) or "Bad request."})
    result = await read(store, redis, keys, low, high, limit=limit, after=after, greeks=True)
    return await asyncio.to_thread(encode_read, result, max_payload)


def greek_values(row: GreekRow) -> dict[str, Any]:
    out = row.to_dict()
    del out["key"], out["minute"]
    return out


def candle_row(candle: Candle, live: bool, greeks: GreekRow | None) -> dict[str, Any]:
    return {
        "minute": candle.minute,
        "open": rupees(candle.open),
        "high": rupees(candle.high),
        "low": rupees(candle.low),
        "close": rupees(candle.close),
        "volume": candle.volume,
        "oi": candle.oi,
        "source": candle.shown_source,
        "live": live,
        "backfilled": candle.backfilled,
        "greeks": greek_values(greeks) if greeks is not None else None,
    }


async def candles_view(store: HistoryStore | None, redis, args: dict[str, Any]) -> dict[str, Any]:
    key = str(args["key"])
    found = await read(
        store, redis, [key], args.get("low"), args.get("high"), limit=int(args["limit"]), newest=True
    )
    series = found.series[0]

    def build() -> dict[str, Any]:
        return {
            "key": key,
            "candles": [
                candle_row(c, c.minute in series.live_minutes, series.greeks.get(c.minute))
                for c in series.candles
            ],
            "history_through": series.through.isoformat() if series.through else None,
        }

    if len(series.candles) < ROWS_ON_THE_LOOP:
        return build()
    return await asyncio.to_thread(build)
