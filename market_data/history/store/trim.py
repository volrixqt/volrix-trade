from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta

from core.catalog.instrument_catalog import NotFound
from core.marketdata import store as live_store
from core.scheduling.market_calendar import IST

from ..database.files import catalog, delta_products, saved_days
from ..database.store import HistoryStore

log = logging.getLogger("volrix.history")

DELTA_PREFIX = "DELTA"
DELTA_PRODUCT = "DELTA_FO:"
KEPT_STRADDLES = ("DELTA_FO",)

Listed = Callable[[list[str]], set[str]]
Persisted = Callable[[date], bool]


def past_days(today: date) -> list[date]:
    return [today - timedelta(days=n) for n in range(live_store.KEEP_DAYS, 0, -1)]


def listed_today(keys: list[str]) -> set[str]:
    indian = [k for k in keys if not k.startswith(DELTA_PREFIX)]
    delta = [k for k in keys if k.startswith(DELTA_PREFIX)]
    try:
        listed = set(catalog().get_many(indian)) if indian else set()
    except NotFound:
        listed = set(indian)
    products = delta_products()
    if products is None or products.day != datetime.now(IST).date():
        return listed | set(delta)
    return listed | {k for k in delta if not k.startswith(DELTA_PRODUCT) or products.get(k) is not None}


async def untrimmed(redis, found: list, names, kept: int = 1) -> list:
    pairs = [names(entry) for entry in found]
    counts = await live_store.sizes(redis, [name for pair in pairs for name in pair])
    width = len(pairs[0]) if pairs else 0
    return [
        entry
        for n, entry in enumerate(found)
        if any(count > kept for count in counts[n * width : (n + 1) * width])
    ]


async def trim_candles(
    redis,
    store: HistoryStore,
    today: date | None = None,
    listed: Listed = listed_today,
    persisted: Persisted | None = None,
) -> tuple[int, list[tuple[str, date]]]:
    today = today or datetime.now(IST).date()
    days = [day for day in past_days(today) if persisted is None or persisted(day)]
    if not days:
        return 0, []
    found = [(day, key) for day in days for key in await live_store.day_keys(redis, day)]
    found = await untrimmed(
        redis, found, lambda entry: (live_store.bar_key(*entry), live_store.greeks_key(*entry))
    )
    if not found:
        return 0, []
    keys = sorted({key for _, key in found})
    covered = await asyncio.to_thread(store.day_coverage, min(day for day, _ in found), keys)
    through = {key: item.end_day for key, item in (await asyncio.to_thread(store.stored, keys)).items()}
    current = await asyncio.to_thread(listed, keys)
    names: list[str] = []
    gaps: list[tuple[str, date]] = []
    checks: dict[date, list[str]] = {}
    for day, key in found:
        if key not in current:
            names += [live_store.bar_key(day, key), live_store.greeks_key(day, key)]
            continue
        end = through.get(key)
        if end is not None and end >= day:
            checks.setdefault(day, []).append(key)
    for day, keys in checks.items():
        holes = await missing_minutes(redis, store, day, keys)
        for key in keys:
            if key in holes:
                gaps.append((key, day))
            else:
                names += kept_names(covered, day, key)
    reopened = await asyncio.to_thread(store.reopen, gaps)
    return await live_store.trim(redis, names), reopened


def kept_names(covered: dict, day: date, key: str) -> list[str]:
    names = [live_store.bar_key(day, key)]
    stored = covered.get(("candles", key, day))
    computed = covered.get(("greeks", key, day))
    if stored is None or (computed is not None and computed[0] >= stored[0]):
        names.append(live_store.greeks_key(day, key))
    return names


async def missing_minutes(redis, store: HistoryStore, day: date, keys: list[str]) -> set[str]:
    holes = set()
    for start in range(0, len(keys), live_store.TRIM_BATCH):
        batch = keys[start : start + live_store.TRIM_BATCH]
        traded = await live_store.traded_minutes(redis, [live_store.bar_key(day, key) for key in batch])
        stored = await asyncio.to_thread(store.candle_minutes, day, batch)
        for key, minutes in zip(batch, traded, strict=True):
            if not minutes.issubset(stored.get(key, ())):
                holes.add(key)
    return holes


async def trim_straddles(redis, store: HistoryStore, today: date | None = None) -> int:
    today = today or datetime.now(IST).date()
    days = past_days(today)
    found = [
        (key, (segment, name, expiry, day))
        for day in days
        for segment, name, expiry, key in await live_store.day_straddles(redis, day)
        if segment not in KEPT_STRADDLES
    ]
    found = await untrimmed(redis, found, lambda entry: (entry[0],), kept=2)
    if not found:
        return 0
    stored = await asyncio.to_thread(
        store.straddle_days, min(entry[3] for _, entry in found), sorted({entry[1] for _, entry in found})
    )
    lasts = await live_store.last_scores(redis, [key for key, _ in found])
    names = [
        key
        for (key, entry), last in zip(found, lasts, strict=True)
        if last is not None and entry in stored and stored[entry] >= last
    ]
    return await live_store.trim(redis, names, keep_first=True)


async def trim_stored(
    redis, store: HistoryStore, straddles_only: bool = False, refill=None, keep_candles=None
) -> int:
    removed, reopened = 0, []
    if not straddles_only:
        persisted = saved_days() if keep_candles is not None and await keep_candles() else None
        removed, reopened = await trim_candles(redis, store, persisted=persisted)
    removed += await trim_straddles(redis, store)
    if removed:
        log.info("Trimmed %d Redis rows of past days the history store has or of expired contracts", removed)
    if reopened:
        sample = ", ".join(f"{key} {day.isoformat()}" for key, day in reopened[:5])
        log.info(
            "History is missing traded minutes Redis has; downloading again: %d (%s)", len(reopened), sample
        )
        if refill is not None:
            try:
                await refill()
            except Exception:
                log.exception("Couldn't ask the history service for a new run")
    return removed


class Trimmer:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.again: bool | None = None
        self.refill = None
        self.jobs = None
        self.keep_candles = None
        self.reason: str | None = None

    def schedule(
        self,
        redis,
        store: HistoryStore | None,
        straddles_only: bool = False,
        refill=None,
        jobs=None,
        reason: str | None = None,
        keep_candles=None,
    ) -> asyncio.Task | None:
        if redis is None or store is None:
            return None
        if refill is not None:
            self.refill = refill
        if jobs is not None:
            self.jobs = jobs
        if keep_candles is not None:
            self.keep_candles = keep_candles
        self.reason = reason or self.reason
        if self.task is not None and not self.task.done():
            self.again = straddles_only if self.again is None else self.again and straddles_only
            return self.task
        self.task = asyncio.get_running_loop().create_task(self._run(redis, store, straddles_only))
        return self.task

    async def _run(self, redis, store: HistoryStore, straddles_only: bool) -> None:
        while True:
            began, removed = time.monotonic(), 0
            try:
                removed = await trim_stored(redis, store, straddles_only, self.refill, self.keep_candles)
            except Exception:
                log.exception("Couldn't trim the stored days in Redis")
            if self.jobs is not None:
                self.jobs.add(
                    "trim straddles" if straddles_only else "trim",
                    self.reason,
                    round(time.monotonic() - began, 2),
                    keep=bool(removed),
                    removed=removed,
                )
            if self.again is None:
                return
            straddles_only, self.again = self.again, None
