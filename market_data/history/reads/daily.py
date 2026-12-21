from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from core.marketdata.daily import MAX_ROWS, encode_daily, parse_day, segments_of
from core.marketdata.ticks import split_key

from ..database.store import HistoryStore


def bar(row: tuple) -> list[Any]:
    day, o, h, lo, c, volume = row
    return [day.isoformat(), float(o), float(h), float(lo), float(c), int(volume or 0)]


def read(
    store: HistoryStore,
    key: str | None,
    underlying: str | None,
    segment: str | None,
    start: date | None,
    end: date | None,
    limit: int,
    newest: bool = True,
) -> tuple[dict[str, Any] | None, list[list[Any]]]:
    meta = store.daily_lookup(key=key, name=underlying, segments=segments_of(segment))
    if meta is None:
        return None, []
    rows = store.daily_rows(meta["key"], start, end, limit, newest)
    return meta, [bar(row) for row in rows]


async def answer(store: HistoryStore | None, payload: dict[str, Any]) -> bytes:
    try:
        key = str(payload.get("key") or "").strip().upper() or None
        if key is not None:
            split_key(key)
        underlying = str(payload.get("underlying") or "").strip().upper() or None
        if key is None and underlying is None:
            raise ValueError("Give a key or an underlying.")
        start = parse_day(payload.get("start"), "start")
        end = parse_day(payload.get("end"), "end")
        segment = payload.get("segment")
        segments_of(segment)
    except (TypeError, ValueError) as exc:
        return encode_daily({"ok": False, "error": str(exc) or "Bad request."})
    if store is None:
        return encode_daily({"ok": False, "error": "The history store isn't open."})
    meta, rows = await asyncio.to_thread(read, store, key, underlying, segment, start, end, MAX_ROWS, False)
    return encode_daily(
        {
            "ok": True,
            "key": meta["key"] if meta else None,
            "through": meta["end_day"] if meta else None,
            "rows": rows,
        }
    )


async def daily_view(store: HistoryStore | None, args: dict[str, Any]) -> dict[str, Any]:
    key = args.get("key") or None
    name = args.get("underlying") or None
    segment = args.get("segment") or None
    low = parse_day(args.get("start"), "start")
    high = parse_day(args.get("end"), "end")
    meta, rows = None, []
    if store is not None:
        meta, rows = await asyncio.to_thread(read, store, key, name, segment, low, high, int(args["limit"]))
    return {
        "key": meta["key"] if meta else key,
        "underlying": meta["name"] if meta else name,
        "segment": meta["segment"] if meta else None,
        "wanted": meta["wanted"] if meta else False,
        "start_day": meta["start_day"] if meta else None,
        "end_day": meta["end_day"] if meta else None,
        "candles": [
            {"day": day, "open": o, "high": h, "low": lo, "close": c, "volume": v}
            for day, o, h, lo, c, v in rows
        ],
    }
