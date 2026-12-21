from __future__ import annotations

import asyncio
import gc
import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any

import numpy as np

from core.greeks import wire
from core.greeks.book import BookState, ContractRow
from core.marketdata import store
from core.marketdata.plan import StreamPlan
from core.scheduling.market_calendar import IST, Calendar

from ..config.greeks import MINUTE_MS, QUEUE_SIZE, SNAPSHOTS, STOP_WAIT
from ..database.greeks import GreeksStoreMixin
from ..nats.greeks import GreeksPublishMixin
from .calculate import build, calculate_live, contains, contract_rows, warm_up
from .lanes import CALENDAR, LIVE, LOAD, REPLAY, Lane
from .replay import ReplayMixin

log = logging.getLogger("volrix.stream.greeks")


class StreamGreeks(ReplayMixin, GreeksPublishMixin, GreeksStoreMixin):
    def __init__(
        self,
        publish: Callable[..., None],
        redis,
        calendar: Calendar | None = None,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self.publish = publish
        self.redis = redis
        self.calendar = calendar or Calendar()
        self.wall_ms = wall_ms
        self.enabled = True
        self.lanes: dict[str, Lane] = {}
        self.running = False
        self.warm = False
        self.warming: asyncio.Task | None = None
        self.day: str | None = None
        self.message: str | None = None
        self.marker = 0
        self.expected: dict[int, frozenset[str]] = {}
        self.done: dict[int, set[str]] = {}
        self.storing = asyncio.Lock()
        self.redo_lock = asyncio.Lock()
        self.redo: set[tuple[str, int, int]] = set()
        self.redo_task: asyncio.Task | None = None
        self.counters = {
            "minutes": 0,
            "rows": 0,
            "valid": 0,
            "dropped": 0,
            "empty": 0,
            "disabled": 0,
            "stale": 0,
            "errors": 0,
            "caught_up": 0,
            "published": 0,
            "stored": 0,
            "straddles": 0,
            "done": 0,
            "recalculated": 0,
            "replays": 0,
            "early": 0,
        }
        self.timing = {"last_ms": 0.0, "max_ms": 0.0, "delay_ms": None, "last_rows": 0}
        self.latency: dict[str, dict[str, Any]] = {}
        self.recalculation: dict[str, Any] | None = None

    def lane(self, exchange: str) -> Lane:
        lane = self.lanes.get(exchange)
        if lane is None:
            executor = ThreadPoolExecutor(1, thread_name_prefix=f"greeks-{exchange.lower()}")
            lane = self.lanes[exchange] = Lane(exchange, executor)
            if self.running:
                self.spawn(lane)
        return lane

    def spawn(self, lane: Lane) -> None:
        lane.task = asyncio.get_running_loop().create_task(
            self.run_lane(lane), name=f"greeks {lane.exchange}"
        )

    def start(self) -> None:
        self.running = True
        for lane in self.lanes.values():
            if lane.task is None:
                self.spawn(lane)
        if self.enabled:
            self.warm_engine()

    def warm_engine(self) -> None:
        if self.warm or self.warming is not None:
            return
        self.warming = asyncio.get_running_loop().create_task(self.warm_task(), name="greeks warm up")

    async def warm_task(self) -> None:
        started = time.perf_counter()
        try:
            await asyncio.to_thread(warm_up)
        except Exception:
            self.counters["errors"] += 1
            self.message = "The Greeks calculation failed to start."
            log.exception("Couldn't warm up the Greeks calculation")
            return
        self.warm = True
        gc.freeze()
        log.info("Greeks calculation ready in %.1f s", time.perf_counter() - started)

    async def stop(self) -> None:
        if self.running:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(lane.queue.join() for lane in self.lanes.values())), STOP_WAIT
                )
            except TimeoutError:
                log.warning("Stopped the Greeks with minutes still queued")
        self.running = False
        tasks = [lane.task for lane in self.lanes.values() if lane.task is not None]
        if self.warming is not None:
            tasks.append(self.warming)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for lane in self.lanes.values():
            lane.task = None
            lane.executor.shutdown(wait=False, cancel_futures=True)
            while not lane.queue.empty():
                job = lane.queue.get_nowait()
                if job[0] == LIVE:
                    self.defer(lane.exchange, job[1])
                    if job[-1] is not None:
                        job[-1](0, False)
                lane.queue.task_done()
        if self.redo_task is not None:
            self.redo_task.cancel()
            await asyncio.gather(self.redo_task, return_exceptions=True)
        if self.redo:
            try:
                await asyncio.wait_for(self.flush_redo(), STOP_WAIT)
            except Exception:
                log.exception("Unable to persist %d pending Greeks minutes at shutdown", len(self.redo))

    def set_calendar(self, calendar: Calendar) -> None:
        self.calendar = calendar
        for lane in self.lanes.values():
            if lane.book is not None:
                lane.queue.put_nowait((CALENDAR, calendar))

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self.enabled:
            return
        self.enabled = enabled
        log.info("Calculate Greeks is %s", "on" if enabled else "off")
        if not enabled:
            return
        if self.running:
            self.warm_engine()
        for lane in self.lanes.values():
            if lane.book is not None:
                lane.queue.put_nowait((REPLAY, [], [], True))

    def load(self, plan: StreamPlan) -> None:
        rows, spots = contract_rows(plan)
        day = None
        try:
            day = date.fromisoformat(plan.day) if plan.day else None
        except ValueError:
            day = None
        self.day = plan.day or self.day
        for exchange in rows.keys() | self.lanes.keys():
            found = rows.get(exchange, [])
            mine = spots.get(exchange, {})
            fingerprint = (day, frozenset(found), frozenset(mine.items())) if found else ()
            lane = self.lane(exchange)
            if not lane.load_failed and fingerprint == (
                lane.requested if lane.requested is not None else lane.contracts
            ):
                continue
            lane.requested = fingerprint
            lane.queue.put_nowait((LOAD, found, mine, day, fingerprint))

    def minute(
        self,
        exchange: str,
        minute: int,
        records: list[bytes],
        expected: tuple[str, ...] | frozenset[str] = (),
        complete: Callable[[int, bool], None] | None = None,
    ) -> None:
        if not self.enabled:
            self.counters["disabled"] += 1
            if complete is not None:
                complete(0, False)
            return
        lane = self.lane(exchange)
        if lane.queue.qsize() >= QUEUE_SIZE:
            self.counters["dropped"] += 1
            self.defer(exchange, minute)
            if complete is not None:
                complete(0, False)
            return
        if lane.busy or lane.queue.qsize() or not self.running or (lane.book is not None and not self.warm):
            self.counters["early"] += 1
            if complete is not None:
                complete(0, False)
            complete = None
        lane.queue.put_nowait((LIVE, minute, records, frozenset(expected), time.perf_counter(), complete))

    async def call(self, lane: Lane, function, *args):
        return await asyncio.get_running_loop().run_in_executor(lane.executor, function, *args)

    async def run_lane(self, lane: Lane) -> None:
        while True:
            job = await lane.queue.get()
            kind = job[0]
            complete = job[-1] if kind == LIVE else None
            count = None
            lane.busy = True
            try:
                if kind == LIVE:
                    count = await self.live(lane, *job[1:-1])
                elif kind == LOAD:
                    await self.load_book(lane, *job[1:])
                elif kind == REPLAY:
                    await self.replay(lane, *job[1:])
                elif kind == CALENDAR and lane.book is not None:
                    await self.call(lane, lane.book.set_calendar, job[1])
            except asyncio.CancelledError:
                if kind == LIVE:
                    self.defer(lane.exchange, job[1])
                raise
            except Exception:
                if kind == LIVE:
                    self.defer(lane.exchange, job[1])
                elif kind == LOAD and lane.contracts != job[-1]:
                    lane.load_failed = True
                self.counters["errors"] += 1
                log.exception("Greeks for %s failed on a %s job", lane.exchange, job[0])
            finally:
                if kind == LOAD and lane.requested == job[-1]:
                    lane.requested = None
                lane.busy = False
                lane.queue.task_done()
                if complete is not None:
                    complete(count or 0, count is not None)

    async def load_book(
        self,
        lane: Lane,
        rows: list[ContractRow],
        spots: dict,
        day: date | None,
        fingerprint: tuple | None = None,
    ) -> None:
        if not rows:
            lane.book = None
            lane.load_failed = False
            lane.contracts = ()
            lane.snapshots.clear()
            lane.last = lane.computed = 0
            lane.day = None
            return
        fingerprint = fingerprint or (day, frozenset(rows), frozenset(spots.items()))
        fresh = lane.book is None or not lane.contracts or lane.contracts[0] != day
        if not fresh:
            old = {row.key: row for row in lane.contracts[1]}
            fresh = lane.contracts[2] != fingerprint[2] or any(
                row.key in old and old[row.key] != row for row in rows
            )
        book = await self.call(lane, build, rows, spots, day, self.calendar, None if fresh else lane.book)
        lane.book = book
        lane.load_failed = False
        lane.contracts = fingerprint
        if fresh:
            lane.snapshots.clear()
            lane.last = lane.computed = 0
        elif lane.computed and not lane.snapshots:
            self.keep(lane, lane.computed, await self.call(lane, book.state))
        log.info("Greeks for %s: %d contracts in %d chains", lane.exchange, len(rows), len(book.chains))
        if fresh and self.enabled:
            await self.replay(lane, [], [], whole_day=True)

    def note(self, exchange: str, minute: int, name: str, received: float) -> None:
        found = self.latency.setdefault(exchange, {})
        if found.get("minute", 0) > minute:
            return
        if found.get("minute") != minute:
            found.clear()
            found["minute"] = minute
        found[name] = round((time.perf_counter() - received) * 1000, 2)

    def keep(self, lane: Lane, minute: int, state: BookState) -> None:
        day = store.candle_day(minute)
        if lane.day != day:
            lane.snapshots.clear()
            lane.day = day
        lane.snapshots[minute] = state
        while len(lane.snapshots) > SNAPSHOTS:
            del lane.snapshots[min(lane.snapshots)]

    async def live(
        self,
        lane: Lane,
        minute: int,
        records: list[bytes],
        expected: frozenset[str],
        received: float,
    ) -> int | None:
        book = lane.book
        rows = np.empty(0, dtype=wire.RECORD)
        straddles: list = []
        priced: list = []
        failed = False
        skipped = None
        if not self.enabled:
            skipped = "disabled"
        elif minute <= lane.computed:
            skipped = "stale"
        elif lane.load_failed or minute > self.wall_ms():
            skipped = "dropped"
        calculated = False
        try:
            if skipped is None and book is not None and records:
                candles = np.frombuffer(b"".join(records), dtype=wire.CANDLE)
                candles = candles[
                    contains(book.identifiers, wire.candle_ids(candles)) & (candles["minute"] == minute)
                ]
                if len(candles):
                    priced, rows, straddles, valid, spent, state = await self.call(
                        lane, calculate_live, book, minute, candles
                    )
                    calculated = True
        except Exception:
            failed = True
            rows, straddles, priced = np.empty(0, dtype=wire.RECORD), [], []
            self.counters["errors"] += 1
            log.exception("Couldn't calculate Greeks for %s at %s", lane.exchange, minute)
        if calculated:
            self.keep(lane, minute, state)
            self.measure(minute, spent, len(rows), valid)
        elif skipped is None and not failed:
            self.counters["empty"] += 1
        if skipped is not None:
            self.counters[skipped] += 1
            if skipped == "dropped":
                self.defer(lane.exchange, minute)
            return None
        if failed:
            self.defer(lane.exchange, minute)
            if lane.snapshots:
                await self.call(lane, book.restore, lane.snapshots[max(lane.snapshots)])
            elif book is not None:
                await self.call(lane, book.reset)
            return None
        lane.computed = minute
        if priced:
            self.publish_straddles(priced, final=False)
        if len(rows):
            self.publish_greeks(rows)
        if straddles:
            self.publish_straddles(straddles, final=True)
        if self.redo:
            await self.flush_redo()
        if await self.store_minute(lane.exchange, minute, rows, straddles, expected, received):
            lane.last = minute
            return int(rows.size)
        self.defer(lane.exchange, minute)
        return None

    def measure(self, minute: int, spent: float, rows: int, valid: int) -> None:
        self.counters["minutes"] += 1
        self.counters["rows"] += rows
        self.counters["valid"] += valid
        self.timing["last_ms"] = round(spent, 3)
        self.timing["max_ms"] = round(max(self.timing["max_ms"], spent), 3)
        self.timing["last_rows"] = rows
        self.timing["delay_ms"] = round(self.wall_ms() - (minute + MINUTE_MS), 1)

    def state(self) -> str:
        if not self.enabled:
            return "off"
        if not any(lane.book is not None for lane in self.lanes.values()):
            return "no_instruments"
        if not self.warm:
            return "warming"
        return "catching_up" if any(lane.replaying for lane in self.lanes.values()) else "ready"

    def status(self) -> dict[str, Any]:
        books = {name: lane.book.status() for name, lane in self.lanes.items() if lane.book is not None}
        totals = {
            key: sum(found.get(key, 0) for found in books.values())
            for key in ("contracts", "chains", "with_forward")
        }
        last = max((lane.last for lane in self.lanes.values()), default=0)
        return {
            "ok": True,
            "at": datetime.now(IST).isoformat(timespec="seconds"),
            "state": self.state(),
            "enabled": self.enabled,
            "warm": self.warm,
            "message": self.message,
            "catalog": {"day": self.day, **totals},
            "lanes": [
                {
                    "exchange": name,
                    "last_minute": lane.last or None,
                    "computed_minute": lane.computed or None,
                    "queued": lane.queue.qsize(),
                    "replaying": lane.replaying,
                    "snapshots": len(lane.snapshots),
                    **books.get(name, {}),
                }
                for name, lane in sorted(self.lanes.items())
            ],
            "last_minute": last or None,
            "last_minutes": {name: lane.last for name, lane in sorted(self.lanes.items()) if lane.last},
            "marker": self.marker or None,
            "recalculation": self.recalculation,
            "counters": dict(self.counters),
            "timing": dict(self.timing),
            "latency": {name: dict(found) for name, found in sorted(self.latency.items())},
            "queue": {"queued": sum(lane.queue.qsize() for lane in self.lanes.values()), "size": QUEUE_SIZE},
        }
