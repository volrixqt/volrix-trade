from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from core.marketdata.history import day_bounds_ms, ist_day

from ..database.store import HistoryStore

STRADDLE_DAY_ROWS = 2000


async def last_stored_view(store: HistoryStore, args: dict[str, Any]) -> dict[str, Any]:
    keys = [str(k) for k in args.get("keys") or []]
    rows = await asyncio.to_thread(store.read_candles, keys, args.get("since"), args.get("until"), 1, True)
    return {"rows": [[row[0], int(row[1]), row[5] / 100] for row in rows]}


async def closes_before_view(store: HistoryStore, args: dict[str, Any]) -> dict[str, Any]:
    keys = [str(k) for k in args.get("keys") or []]
    return {"closes": await asyncio.to_thread(store.closes_before, keys, int(args["end"]))}


def _open_of(value, close) -> float | None:
    value = value if value is not None else close
    return float(value) if value is not None else None


async def straddle_open_view(store: HistoryStore, args: dict[str, Any]) -> dict[str, Any]:
    found = (str(args["segment"]), str(args["name"]), date.fromisoformat(str(args["expiry"])))
    last = await asyncio.to_thread(store.straddle_rows, *found, args.get("since"), args.get("until"), 1)
    if not last:
        return {"open": None}
    day = ist_day(int(last[0][0]))
    start, end = day_bounds_ms(day, day)
    rows = await asyncio.to_thread(store.straddle_rows, *found, start, end, STRADDLE_DAY_ROWS)
    return {"open": _open_of(rows[0][6], rows[0][2]) if rows else None}
