from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import date
from typing import Any

from core.marketdata.plan import StreamPlan
from core.marketdata.settings import DEFAULTS, MarketDataSettings
from core.marketdata.ticks import (
    Tick,
    TickBatch,
)

from ..candles.builder import CandleBuilder
from ..candles.clock import SessionClock
from ..candles.engine import CandleEngine
from ..config.hub import STANDBY_MS
from ..database.archive import ArchiveStage
from ..database.bars import RedisStage
from ..greeks.greeks import StreamGreeks
from ..nats.distributor import Distributor
from ..nats.minutes import MinuteEvents
from ..queues.stages import InProcessInput
from .alerts import AlertsMixin
from .arbitration import ArbitrationMixin
from .emit import EmitMixin
from .gaps import GapsMixin
from .placement import PlacementMixin
from .routes import GAP_START, HubCounters, Route, _newer
from .sources import SourcePool
from .status import HubStatusMixin
from .timer import TimerMixin
from .watch import WatchMixin

log = logging.getLogger("volrix.stream.hub")


class Hub(
    PlacementMixin,
    EmitMixin,
    ArbitrationMixin,
    GapsMixin,
    AlertsMixin,
    TimerMixin,
    WatchMixin,
    HubStatusMixin,
):
    def __init__(
        self,
        pool: SourcePool,
        sessions: SessionClock,
        *,
        source: InProcessInput,
        distributor: Distributor,
        redis: RedisStage,
        archive: ArchiveStage,
        alert: Callable[[dict[str, Any]], None] | None = None,
        settings: MarketDataSettings = DEFAULTS,
        mono: Callable[[], float] = time.monotonic,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        gaps: Callable[[dict[str, Any]], None] | None = None,
        greeks: StreamGreeks | None = None,
    ) -> None:
        self.pool = pool
        self.greeks = greeks
        self.sessions = sessions
        self.source = source
        self.distributor = distributor
        self.redis = redis
        self.minute_events = MinuteEvents(distributor.publish, self.note_minute)
        self.archive = archive
        self.alert = alert
        self.gaps = gaps
        self.backfills: deque[dict[str, Any]] = deque(maxlen=10)
        self.settings = settings
        self.mono = mono
        self.wall_ms = wall_ms
        self.routes: dict[str, Route] = {}
        self.placement_lock = asyncio.Lock()
        self.generation = 0
        self.settings_gen = 0
        self.placed_oi = settings.open_interest
        self.plan: StreamPlan | None = None
        self.counters = HubCounters()
        self.engine = CandleEngine(sessions, counters=self.counters)
        self.switches: deque[dict[str, Any]] = deque(maxlen=50)
        self.alerted: dict[str, float] = {}
        self.away: set[tuple[int, int]] = set()
        self.heard: dict[str, float] = {}
        self.restarted: dict[str, float] = {}
        self.exchange_listeners: list[asyncio.Queue] = []
        self.rearm = asyncio.Event()
        self.closer = asyncio.Event()
        self.background = False
        self.records: dict[tuple[str, int], list[bytes]] = {}
        self.revised: set[tuple[str, int]] = set()
        self.standby: dict[str, deque[tuple[Tick, int, int, int]]] = {}
        self.wake_at = 0
        self.unplaced: list[str] = []
        self.hot_unplaced: list[str] = []
        self.unmovable: set[str] = set()
        self.watermark = 0
        self.loaded_at = 0.0
        self.floor = 0
        self.lagging: set[str] = set()
        self.subjects: dict[tuple[str, int], str] = {}
        self.today: tuple[int, date] = (0, date.min)
        self.watches: dict[str, tuple[float, frozenset[tuple[int, bytes]]]] = {}
        self.watched: dict[int, frozenset[bytes]] = {}
        self.watch_until = 0.0

    @property
    def builder(self) -> CandleBuilder:
        return self.engine.builder

    @property
    def minute_closes(self) -> dict[str, deque[dict[str, Any]]]:
        return self.engine.minute_closes

    @property
    def feed_closes(self) -> dict[str, dict[str, dict[str, int]]]:
        return self.engine.feed_closes

    async def load(self, plan: StreamPlan) -> None:
        async with self.placement_lock:
            self.generation += 1
            await self._load(plan)

    async def _load(self, plan: StreamPlan) -> None:
        self.placed_oi = self.settings.open_interest
        now = self.mono()
        persisted = await self.redis.watermark()
        if persisted and persisted > self.watermark:
            self.watermark = persisted
        now_ms = self.wall_ms()
        self.plan = plan
        self.rearm.set()
        if self.greeks is not None:
            self.greeks.load(plan)
        self.loaded_at = now
        self.engine = self._engine(plan.segments)
        self.records = {}
        self.revised = set()
        self.standby = {}
        floor = self.floor = self.engine.start(now_ms, self.watermark)
        self._event("start", now_ms, floor=floor, segments=sorted(plan.segments))
        self.pool.set_accounts(plan.accounts)
        self.routes = {
            i.key: Route(i, i.primary, started=now, generation=self.generation) for i in plan.instruments
        }
        self.unplaced = []
        self.hot_unplaced = []
        await self._place(plan.instruments)
        self._gap(GAP_START, [i.key for i in plan.instruments], floor, now_ms)

    async def unload(self) -> None:
        async with self.placement_lock:
            self.generation += 1
            await self._unload()

    async def _unload(self) -> None:
        await self.pool.halt()
        while (batch := self.source.take()) is not None:
            try:
                self.process(batch)
            except Exception:
                log.exception("Couldn't process a batch from %s", batch.connection)
        now_ms = self.wall_ms()
        self._emit(self.engine.stop(now_ms))
        self._event("stop", now_ms)
        self.pool.clear()
        self.routes = {}
        self.plan = None
        self.rearm.set()
        self.engine = self._engine()
        self.records = {}
        self.revised = set()
        self.standby = {}

    def add_minute_listener(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self.exchange_listeners.append(queue)
        return queue

    def apply_settings(self, settings: MarketDataSettings) -> None:
        changed = settings.open_interest != self.settings.open_interest
        if settings != self.settings:
            self.settings_gen += 1
            self.standby.clear()
        self.settings = settings
        if changed:
            self.engine.builder.clear_oi()
            self._event("clear_oi", self.wall_ms())

    def _accept_after_switch(
        self, tick: Tick, route: Route, stamp: tuple[str, int], replay: bool = False
    ) -> bool:
        delta = tick.key.startswith("DELTA_FO:")
        if not _newer(tick, route, replay):
            if (
                not delta
                and tick.volume is not None
                and route.since_volume is not None
                and tick.volume < route.since_volume
            ):
                self.builder.stats.carry_behind += 1
            return False
        if tick.ltq and delta:
            state = self.builder.states.get(tick.key)
            if state is not None and state.delta is not None and state.delta.duplicate(tick, stamp):
                return False
        if not replay and not tick.oi_only:
            route.switched_at = None
        return True

    def process(self, batch: TickBatch) -> None:
        counters = self.counters
        counters.batches += 1
        ticks = batch.ticks
        counters.ticks += len(ticks)
        name = batch.connection
        connector = self.pool.named.get(name)
        if connector is None or connector.epoch != batch.epoch:
            counters.stale += len(ticks)
            return
        now = self.mono()
        self.heard[name] = now
        buffered = self.standby.get(name)
        if buffered and buffered[-1][1] != batch.epoch:
            self.standby.pop(name)
        routes = self.routes
        placed = self.pool.placed
        account = batch.account
        stamp = (name, batch.epoch)
        accepted: list[Tick] = []
        standby = None
        for tick in ticks:
            key = tick.key
            route = routes.get(key)
            if route is None:
                counters.unknown += 1
                continue
            owner = placed.get((account, key))
            if owner is not connector:
                counters.inactive += 1
                continue
            if not self.settings.open_interest:
                tick.oi = None
                if tick.oi_only:
                    continue
            route.seen[account] = now
            route.stamps[account] = stamp
            if route.active != account:
                counters.inactive += 1
                if standby is None:
                    standby = self.standby.get(name)
                    if standby is None:
                        standby = self.standby[name] = deque()
                standby.append((tick, batch.epoch, route.generation, self.settings_gen))
                continue
            if route.switched_at is not None and not self._accept_after_switch(tick, route, stamp):
                counters.inactive += 1
                continue
            accepted.append(tick)
        now_ms = self.wall_ms()
        if standby:
            cutoff = now_ms - STANDBY_MS
            while standby and standby[0][0].recv_ts < cutoff:
                standby.popleft()
        if not accepted:
            return
        accepted, records = self._pack_ticks(name, accepted)
        if not accepted:
            return
        counters.accepted += len(accepted)
        result = self.engine.ingest(name, batch.epoch, accepted, now_ms)
        self._emit_ticks(name, batch.account, batch.epoch, records, now_ms, accepted)
        self._emit(result)
        if result.deadline and result.deadline < self.wake_at:
            self.wake_at = result.deadline
            self.rearm.set()
        if self.engine.closing:
            self.closer.set()

    async def run_input(self) -> None:
        source = self.source
        outputs = (self.distributor, self.redis, self.archive)
        while True:
            batch = await source.get()
            try:
                self.process(batch)
            except Exception:
                log.exception("Couldn't process a batch from %s", batch.connection)
            for stage in outputs:
                if stage.full:
                    await stage.room()
