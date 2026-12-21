from __future__ import annotations

import logging
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import numpy as np

from core.greeks import wire
from core.marketdata import store
from core.scheduling.market_calendar import IST

from ..config.greeks import EMPTY_REDO_MS, MINUTE_MS, SETTLE_MS
from .calculate import calculate
from .lanes import REPLAY, Lane

log = logging.getLogger("volrix.stream.greeks")


class ReplayMixin:
    async def backfilled(self) -> None:
        if not self.enabled or self.redis is None:
            return
        day = store.candle_day(self.wall_ms())
        if self.redo:
            await self.flush_redo()
        redo = await store.greeks_redo(self.redis, day)
        by_exchange: dict[str, tuple[list, list]] = {}
        for member, exchange, start, end in redo:
            lane = self.lanes.get(exchange)
            if lane is None or lane.book is None:
                continue
            windows, members = by_exchange.setdefault(exchange, ([], []))
            windows.append((start, end))
            members.append(member)
        for exchange, (windows, members) in by_exchange.items():
            self.lanes[exchange].queue.put_nowait((REPLAY, windows, members))

    async def replay(
        self, lane: Lane, windows: list[tuple[int, int]], members: list[str], whole_day: bool = False
    ) -> None:
        book = lane.book
        if book is None or self.redis is None or not self.enabled:
            return
        lane.replaying = True
        started = time.perf_counter()
        try:
            day = store.candle_day(self.wall_ms())
            if self.redo:
                await self.flush_redo()
            if whole_day:
                windows, members = [], []
                for member, exchange, start, end in await store.greeks_redo(self.redis, day):
                    if exchange == lane.exchange:
                        windows.append((start, end))
                        members.append(member)
            book = await self.call(lane, deepcopy, book)
            working = replace(lane, book=book, snapshots=lane.snapshots.copy())
            settled = self.wall_ms() - SETTLE_MS - MINUTE_MS
            upto = max(lane.computed, settled) if whole_day else lane.computed or settled
            if windows:
                upto = max(upto, min(settled, max(end for _, end in windows) - MINUTE_MS))
            start = None if whole_day or not windows else min(w[0] for w in windows)
            rewrite = min(w[0] for w in windows) if windows else None
            earlier = [m for m in working.snapshots if start is not None and m < start]
            if earlier:
                base = max(earlier)
                await self.call(lane, book.restore, working.snapshots[base])
                first = base + MINUTE_MS
            else:
                await self.call(lane, book.reset)
                first = 0
            for later in [m for m in working.snapshots if m >= first]:
                del working.snapshots[later]
            marker = await store.greeks_marker(self.redis, lane.exchange)
            if marker is not None and (store.candle_day(marker) != day or marker > self.wall_ms()):
                marker = None
            candles = await self.day_candles(book, day, first, upto)
            bounds = np.flatnonzero(np.diff(candles["minute"])) + 1 if len(candles) else []
            stored = minutes = 0
            last = 0
            replayed = set()
            for mine in np.split(candles, bounds) if len(candles) else []:
                minute = int(mine["minute"][0])
                rows, straddles, _, _, state = await self.call(lane, calculate, book, minute, mine)
                self.keep(working, minute, state)
                replayed.add(minute)
                minutes += 1
                last = minute
                if marker is None or minute > marker or (rewrite is not None and minute >= rewrite):
                    self.counters["stored"] += await store.write_minute(
                        self.redis, minute, wire.members(rows), straddles
                    )
                    stored += 1
            self.counters["caught_up"] += minutes
            self.counters["replays"] += 1
            if not self.enabled:
                return
            expired = self.wall_ms() - EMPTY_REDO_MS
            scanned = [
                (member, end, any(start <= at < max(end, start + 1) for at in replayed))
                for member, (start, end) in zip(members, windows, strict=False)
                if first <= start and upto + MINUTE_MS >= end
            ]
            empty = [member for member, end, hit in scanned if not hit and end <= expired]
            if empty:
                await store.clear_greeks_redo(self.redis, day, empty)
            if lane.snapshots and last < max(lane.snapshots):
                return
            advance = last and (marker is None or last > marker)
            if advance:
                await store.write_greeks_markers(self.redis, {lane.exchange: last})
            completed = [member for member, _, hit in scanned if hit]
            if completed:
                await store.clear_greeks_redo(self.redis, day, completed)
            if last:
                lane.book = working.book
                lane.snapshots = working.snapshots
                lane.day = working.day
                lane.last = max(lane.last, last)
                lane.computed = max(lane.computed, last)
            seconds = round(time.perf_counter() - started, 2)
            if windows:
                self.counters["recalculated"] += stored
                self.recalculation = {
                    "at": datetime.now(IST).isoformat(timespec="seconds"),
                    "exchange": lane.exchange,
                    "windows": [list(w) for w in windows],
                    "from": first or None,
                    "minutes": minutes,
                    "stored": stored,
                    "seconds": seconds,
                }
            if advance:
                self.publish_done(lane.exchange, last)
            log.info(
                "Greeks for %s replayed %d minute(s) from %s (%d stored) in %.2f s",
                lane.exchange,
                minutes,
                "the day's start"
                if not first
                else datetime.fromtimestamp(first / 1000, IST).strftime("%H:%M"),
                stored,
                seconds,
            )
        finally:
            lane.replaying = False
