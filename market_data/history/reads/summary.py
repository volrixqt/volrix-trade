from __future__ import annotations

import asyncio
from collections.abc import Collection
from typing import Any

from core.marketdata.history import KINDS

from ..database.store import HistoryStore

SEGMENTS = ("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO")
EMPTY_STORE = {
    "instruments": 0,
    "rows": 0,
    "size_bytes": 0,
    "kinds": [{"kind": k, "wanted": 0, "stored": 0, "rows": 0, "first": None, "last": None} for k in KINDS],
    "unwanted": 0,
    "continuous": 0,
    "daily": {"wanted": 0, "stored": 0, "rows": 0, "first": None, "last": None},
}
EMPTY_GREEKS = {"rows": 0, "days": 0, "pending": 0, "straddles": 0}


def empty_summary() -> tuple[dict, dict, dict, dict]:
    return (
        dict(EMPTY_STORE),
        dict.fromkeys(SEGMENTS),
        dict(EMPTY_GREEKS),
        dict.fromkeys(SEGMENTS, 0),
    )


class Summaries:
    def __init__(self) -> None:
        self.cached: tuple[int, tuple] | None = None

    async def get(self, store: HistoryStore, opened) -> tuple[dict, dict, dict, dict]:
        if self.cached is not None and self.cached[0] == store.generation:
            return self.cached[1]
        if await opened() is None:
            return empty_summary()
        generation = store.generation
        found = await asyncio.gather(
            asyncio.to_thread(store.summary),
            asyncio.to_thread(store.through),
            asyncio.to_thread(store.greek_summary),
            asyncio.to_thread(store.waiting),
        )
        if store.generation == generation:
            self.cached = (generation, tuple(found))
        return tuple(found)


async def summary_view(summaries: Summaries, store: HistoryStore, opened, jobs) -> dict[str, Any]:
    summary, through, greeks, waiting = await summaries.get(store, opened)
    return {
        "store": {**summary, "greeks": greeks},
        "through": through,
        "waiting": waiting,
        "jobs": jobs.status(),
    }


async def instruments_view(store: HistoryStore, args: dict[str, Any]) -> dict[str, Any]:
    total, rows = await asyncio.to_thread(
        store.list_instruments,
        args.get("kind") or None,
        str(args.get("q") or ""),
        args.get("wanted"),
        int(args["limit"]),
        int(args["offset"]),
    )
    return {"total": total, "instruments": rows}


async def series_view(store: HistoryStore) -> dict[str, Any]:
    return {"series": await asyncio.to_thread(store.series_list)}


async def delete_stored(store: HistoryStore, keys: list[str] | None, keep: Collection[str]) -> dict[str, Any]:
    kept: list[str] = []
    if keys is not None:
        instruments, rows = await asyncio.to_thread(store.delete, keys)
    else:
        unwanted = await asyncio.to_thread(store.unwanted_keys)
        kept = [k for k in unwanted if k in keep]
        instruments, rows = await asyncio.to_thread(store.delete, [k for k in unwanted if k not in keep])
    return {"ok": True, "instruments": instruments, "rows": rows, "kept": len(kept)}
