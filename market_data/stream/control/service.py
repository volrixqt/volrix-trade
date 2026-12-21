from __future__ import annotations

import asyncio
import gc
import logging
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.marketdata.plan import StreamPlan
from core.marketdata.settings import DEFAULTS, MarketDataSettings
from core.scheduling.market_calendar import ALL_WEEK, IST, Calendar
from core.system.files import Cached, folder_bytes

from ..candles.clock import SessionClock
from ..config.control import DRAIN_SECONDS, HEARTBEAT, LAG_SAMPLES, RETRY_START, TICK_FILES_EVERY
from ..connectors import CONNECTORS, ConnectorOptions
from ..database.archive import ArchiveStage
from ..database.bars import RedisStage
from ..database.tickfile import prune
from ..greeks.greeks import StreamGreeks
from ..hub.hub import Hub
from ..hub.sources import SourcePool
from ..nats.access import NatsAccess
from ..nats.distributor import Distributor
from ..nats.jetstream import AlertStage, BackfillStage, backfill_request
from ..nats.requests import RequestsMixin
from ..nats.status import StatusPublishMixin
from ..nats.subscriptions import SubscriptionsMixin
from ..queues.stages import InProcessInput
from .plan import PlanMixin
from .sessions import SessionsMixin
from .status import StatusMixin, iso

log = logging.getLogger("volrix.stream")


class StreamService(
    RequestsMixin, SubscriptionsMixin, StatusPublishMixin, SessionsMixin, PlanMixin, StatusMixin
):
    def __init__(self, nc, redis, js, ticks_dir: Path | str | None) -> None:
        self.nc = nc
        self.ticks_dir = Path(ticks_dir) if ticks_dir else None
        self.calendar = Calendar()
        self.sessions = SessionClock(self.calendar)
        self.settings: MarketDataSettings = DEFAULTS
        self.options = ConnectorOptions()
        self.input = InProcessInput()
        self.distributor = Distributor(nc)
        self.redis = RedisStage(redis)
        self.archive = ArchiveStage(self.ticks_dir)
        self.tick_files = (
            Cached(TICK_FILES_EVERY, lambda: folder_bytes(self.ticks_dir)) if self.ticks_dir else None
        )
        self.alerts = AlertStage(js)
        self.backfill = BackfillStage(js, redis)
        self.access = NatsAccess(nc)
        self.pool = SourcePool(CONNECTORS, self.access, self.input, self.options)
        self.greeks = StreamGreeks(self.distributor.publish, redis, self.calendar)
        self.hub = Hub(
            self.pool,
            self.sessions,
            source=self.input,
            distributor=self.distributor,
            redis=self.redis,
            archive=self.archive,
            alert=self.alerts.put,
            settings=self.settings,
            gaps=self.request_backfill,
            greeks=self.greeks,
        )
        self.segments: set[str] = set()
        self.plan_summary: dict[str, Any] | None = None
        self.plan_fetched: float | None = None
        self.plan_attempt: float | None = None
        self.manual: str | None = None
        self.manual_until: datetime | None = None
        self.running = False
        self.state = "idle"
        self.message: str | None = None
        self.started_at: datetime | None = None
        self.plan: StreamPlan | None = None
        self.clock_keys: tuple[list, int, list[str]] | None = None
        self.scheduled_on: frozenset[str] | None = None
        self.refresh_at: datetime | None = None
        self.delta_attempt = 0.0
        self.replan: str | None = None
        self.changes: str | None = None
        self.changes_since = 0.0
        self.apply_at = 0.0
        self.recentred = time.monotonic()
        self.next_attempt = 0.0
        self.pruned: tuple | None = None
        self.loaded = {"calendar": False, "settings": False}
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.tasks: list[asyncio.Task] = []
        self.lags: deque[float] = deque(maxlen=LAG_SAMPLES)

    def request_backfill(self, summary: dict[str, Any]) -> None:
        self.backfill.put(backfill_request(datetime.now(IST).date().isoformat(), summary))

    def apply_settings(self, settings: MarketDataSettings) -> None:
        if settings != self.settings:
            log.info("Market-data settings: %s", settings.to_dict())
        if self.running and (
            settings.open_interest != self.settings.open_interest or settings.greeks != self.settings.greeks
        ):
            self.changed("market data settings changed")
            self.wake.set()
        self.settings = settings
        self.hub.apply_settings(settings)
        self.greeks.set_enabled(settings.greeks)
        self.options.open_interest = settings.open_interest
        self.pruned = None

    async def start_stream(self, reason: str) -> None:
        self.state = "starting"
        self.message = None
        plan = await self.fetch_plan(quotes=True)
        if plan is None:
            self.state = "error"
            self.next_attempt = time.monotonic() + RETRY_START
            return
        opened = self.open_exchanges(datetime.now(IST))
        active = self.active(plan, opened)
        if not active.instruments:
            self.state = "idle"
            self.message = "Nothing to stream: no enabled selection has instruments today."
            self.next_attempt = time.monotonic() + RETRY_START
            return
        await self.hub.load(active)
        self.plan = plan
        self.scheduled_on = opened
        if self.plan_summary is not None:
            self.plan_summary["active"] = len(active.instruments)
        self.running = True
        self.started_at = datetime.now(UTC)
        gc.freeze()
        self.state = "streaming"
        log.info(
            "Streaming %d instruments on %d account(s) (%s)",
            len(active.instruments),
            len({i.primary for i in active.instruments}),
            reason,
        )

    async def stop_stream(self, reason: str) -> None:
        self.state = "stopping"
        await self.hub.unload()
        self.running = False
        self.plan = None
        self.scheduled_on = None
        self.started_at = None
        self.state = "idle"
        log.info("Stopped streaming (%s)", reason)

    async def step(self) -> None:
        async with self.lock:
            now = datetime.now(IST)
            today = now.date()
            if self.ticks_dir is not None and self.pruned != (today, self.settings.tick_days):
                removed = await asyncio.to_thread(prune, self.ticks_dir, self.settings.tick_days, today)
                if removed:
                    log.info("Removed tick files for %s", ", ".join(removed))
                self.pruned = (today, self.settings.tick_days)
            always = any(s in ALL_WEEK for s in self.segments)
            if (not self.running or always) and self.plan_due(time.monotonic()):
                self.plan_attempt = time.monotonic()
                await self.fetch_plan(quotes=False, summary=not self.running)
            if self.manual and self.manual_until and now >= self.manual_until:
                log.info("Manual %s ended; following the schedule again", self.manual)
                self.manual = self.manual_until = None
            open_now, _ = self.window(now)
            want = self.manual == "start" or (self.manual is None and open_now)
            if want and self.running:
                await self.follow(now)
            elif want and not self.running:
                if time.monotonic() >= self.next_attempt:
                    await self.start_stream("manual start" if self.manual == "start" else "session")
            if not want and self.running:
                await self.stop_stream("manual stop" if self.manual == "stop" else "session ended")
            elif not want and self.state not in ("idle",):
                self.state = "idle"

    async def control(self, action: str) -> dict[str, Any]:
        if action not in ("start", "stop", "auto"):
            return {"ok": False, "error": "Use start, stop or auto."}
        now = datetime.now(IST)
        if action == "auto":
            self.manual = self.manual_until = None
        else:
            _, change = self.window(now)
            self.manual = action
            self.manual_until = change
            self.next_attempt = 0.0
            if action == "start" and not self.running:
                self.state = "starting"
            elif action == "stop" and self.running:
                self.state = "stopping"
        log.info("Control: %s (until %s)", action, iso(self.manual_until) or "changed again")
        self.wake.set()
        return self.status()

    def start_tasks(self) -> None:
        for name, coro in (
            ("hub input", self.hub.run_input()),
            ("minute timer", self.hub.run_timer()),
            ("minute closer", self.hub.run_closer()),
            ("arbiter", self.hub.run_arbiter()),
            ("nats out", self.distributor.run()),
            ("redis out", self.redis.run()),
            ("tick files", self.archive.run()),
            ("alerts", self.alerts.run()),
            ("backfill", self.backfill.run()),
            ("status", self.publish_status()),
            ("loop lag", self.watch_loop()),
        ):
            self.tasks.append(asyncio.create_task(coro, name=name))
        self.greeks.start()

    async def run(self, stop: asyncio.Event) -> None:
        await self.subscribe()
        self.start_tasks()
        while not stop.is_set():
            HEARTBEAT.touch()
            if not self.loaded["calendar"]:
                await self.fetch_calendar()
            if not self.loaded["settings"]:
                await self.fetch_settings()
            try:
                await self.step()
            except Exception:
                log.exception("Control step failed")
            self.wake.clear()
            try:
                await asyncio.wait_for(self._wait(stop), 1.0)
            except TimeoutError:
                pass
        await self.shutdown()

    async def shutdown(self) -> None:
        if self.running:
            await self.stop_stream("shutdown")
        await self.greeks.stop()
        stages = (self.distributor, self.redis, self.archive, self.alerts, self.backfill)

        async def drain_market_data() -> None:
            await self.redis.drain()
            await self.distributor.drain()

        async def drain() -> None:
            await asyncio.gather(
                drain_market_data(), self.archive.drain(), self.alerts.drain(), self.backfill.drain()
            )

        try:
            await asyncio.wait_for(drain(), DRAIN_SECONDS)
        except TimeoutError:
            for stage in stages:
                if stage.pending:
                    log.warning(
                        "Shut down with %d %s still waiting for %s", stage.pending, stage.unit, stage.name
                    )
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.archive.aclose()

    async def _wait(self, stop: asyncio.Event) -> None:
        waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(self.wake.wait())]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
