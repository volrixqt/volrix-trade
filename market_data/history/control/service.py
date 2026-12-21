from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.marketdata.history import spool_dir
from core.scheduling.market_calendar import Calendar
from core.system.process import figure

from ..backfill.backfill import Backfills
from ..backfill.records import Request
from ..config.control import DEBOUNCE, HEARTBEAT, RECENT_RUNS, RETRY_AFTER, STOP_GRACE, STREAM_REASONS
from ..config.download import WORKERS
from ..database.backfill import PendingMixin
from ..database.spool import SpoolMixin
from ..download.clients import default_pacer
from ..download.download import Downloader
from ..download.pacing import SharedPacers
from ..download.records import iso
from ..greeks.greeks import LOAD, GreeksStep
from ..nats.grants import NatsGrants
from ..nats.requests import RequestsMixin
from ..nats.subscriptions import SubscriptionsMixin
from ..store.keeper import Keeper
from ..store.store import count

log = logging.getLogger("volrix.history")


class HistoryService(RequestsMixin, SubscriptionsMixin, PendingMixin, SpoolMixin):
    def __init__(
        self,
        nc,
        js=None,
        spool: Path | str | None = None,
        workers: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        downloader: Callable[..., Downloader] = Downloader,
        greeks_engine: Any = LOAD,
        redis: Any = None,
        backfill_clients: Any = None,
        keeper: Keeper | None = None,
    ) -> None:
        self.nc = nc
        self.js = js
        self.spool = Path(spool) if spool else spool_dir()
        self.download_workers = workers
        self.workers = workers or WORKERS
        self.clock = clock
        self.make_downloader = downloader
        self.calendar = Calendar()
        self.loaded = {"calendar": False}
        self.access = NatsGrants(nc)
        self.state = "idle"
        self.run_id: str | None = None
        self.reason: str | None = None
        self.started_at: datetime | None = None
        self.message: str | None = None
        self.due: float | None = None
        self.immediate = False
        self.pending_reason: str | None = None
        self.queued = False
        self.queued_reason: str | None = None
        self.retry_at: datetime | None = None
        self.last: dict[str, Any] | None = None
        self.runs: deque[dict[str, Any]] = deque(maxlen=RECENT_RUNS)
        self.downloader: Downloader | None = None
        self.task: asyncio.Task | None = None
        self.halt = False
        self.wake = asyncio.Event()
        self.keeper = keeper or Keeper(
            nc, self.spool, redis, calendar=lambda: self.calendar, refill=lambda: self.trigger("refill")
        )
        self.greeks = GreeksStep(
            self.keeper.greeks_next,
            self.keeper.greeks_ingest,
            self.spool,
            lambda: self.calendar,
            greeks_engine,
        )
        self.greeks_wanted = True
        self.redis = redis
        self.pacers = SharedPacers(default_pacer)
        self.backfills = Backfills(
            nc,
            redis,
            self.spool,
            self.access,
            lambda: self.calendar,
            self.pacers,
            workers=self.workers,
            clients=backfill_clients,
            planner=self.keeper.backfill_plan,
        )

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def trigger(self, reason: str, delay: float = 0.0) -> None:
        if self.running:
            self.queued = True
            self.queued_reason = reason
            log.info("History sync requested (%s); queued after the current run", reason)
            return
        self.schedule(reason, delay)

    def schedule(self, reason: str, delay: float = 0.0) -> None:
        now = self.clock()
        if delay <= 0:
            if not self.immediate:
                self.pending_reason = reason
            self.immediate = True
            self.due = now
        elif not self.immediate:
            self.due = max(self.due or 0.0, now + delay)
            self.pending_reason = reason
        self.wake.set()

    def download_due(self) -> bool:
        return self.due is not None and self.clock() >= self.due

    def greeks_due(self) -> bool:
        return (
            self.greeks_wanted
            and self.loaded["calendar"]
            and (not self.running or self.downloader is not None)
            and not self.greeks.running
            and not self.download_due()
        )

    def start_greeks(self) -> asyncio.Task:
        self.greeks_wanted = False
        task = self.greeks.start(self.download_due, self.busy_keys)
        task.add_done_callback(lambda _task: self.wake.set())
        return task

    def busy_keys(self) -> list[str]:
        downloader = self.downloader
        return downloader.outstanding() if self.running and downloader is not None else []

    def due_now(self) -> bool:
        if self.running or not self.loaded["calendar"]:
            return False
        if self.due is None and self.retry_at is not None and datetime.now(UTC) >= self.retry_at:
            self.trigger("retry")
        return self.due is not None and self.clock() >= self.due

    def start(self) -> asyncio.Task:
        reason = self.pending_reason or "sync"
        self.due = None
        self.immediate = False
        self.pending_reason = None
        self.queued = False
        self.queued_reason = None
        self.halt = False
        self.task = asyncio.create_task(self.run_once(reason), name="history run")
        return self.task

    async def run_once(self, reason: str) -> dict[str, Any] | None:
        self.state = "planning"
        self.reason = reason
        self.message = None
        self.retry_at = None
        self.started_at = datetime.now(UTC)
        began = time.monotonic()
        summary = None
        failed = False
        outcome = "up to date"
        try:
            plan = await self.fetch_plan(reason)
            if plan is None:
                failed = self.message is not None
                outcome = "failed" if failed else outcome
                return None
            if self.halt:
                log.info("History run %s not started: stopped while planning", plan.id)
                outcome = "stopped"
                return None
            self.run_id = plan.id
            self.state = "downloading"
            self.downloader = self.make_downloader(
                plan,
                access=self.access,
                ingest=lambda name, items: self.ingest(plan.id, name, items),
                daily_ingest=lambda name, items: self.ingest_daily(plan.id, name, items),
                calendar=self.calendar,
                spool=self.spool,
                workers=self.download_workers,
                pacers=self.pacers.normal,
            )
            log.info(
                "History run %s: %d item(s), %d daily item(s) (%s)", plan.id, len(plan.items), len(plan.daily), reason
            )
            summary = await self.downloader.run()
            self.last = summary
            outcome = summary["state"]
            failed = summary["state"] == "failed" or summary["failed"] > 0
            log.info(
                "History run %s %s: %d done, %d failed, %d rows, %d requests in %.0f s (%s)",
                plan.id,
                summary["state"],
                summary["done"],
                summary["failed"],
                summary["rows"],
                summary["requests"],
                time.monotonic() - began,
                reason,
            )
            await self.report(summary)
            return summary
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("History run failed")
            self.message = f"The history run failed ({type(exc).__name__})."
            failed = True
            outcome = "failed"
            return summary
        finally:
            self.runs.appendleft(
                {
                    "run": self.run_id,
                    "reason": reason,
                    "state": outcome,
                    "started_at": iso(self.started_at),
                    "seconds": round(time.monotonic() - began, 1),
                    **{k: summary.get(k, 0) if summary else 0 for k in ("items", "done", "failed", "rows")},
                    "message": self.message,
                }
            )
            stopped = summary is not None and summary["state"] == "stopped"
            if failed and not stopped:
                self.retry_at = datetime.now(UTC) + RETRY_AFTER
            if not self.halt:
                self.greeks_wanted = True
            self.state = "idle"
            self.downloader = None
            self.run_id = None
            self.keeper.run_finished()
            if self.queued:
                self.schedule(self.queued_reason or "queued")
                self.queued = False
                self.queued_reason = None
            self.wake.set()

    def stop(self) -> None:
        self.due = None
        self.immediate = False
        self.pending_reason = None
        self.queued = False
        self.queued_reason = None
        self.retry_at = None
        self.greeks_wanted = False
        self.greeks.stop()
        if self.running:
            self.halt = True
            self.state = "stopping"
        if self.downloader is not None:
            self.downloader.stop("Stopped.")

    async def control(self, action: str) -> dict[str, Any]:
        if action == "run":
            self.trigger("manual")
        elif action == "stop":
            self.stop()
        else:
            return {"ok": False, "error": "Use run or stop."}
        log.info("Control: %s", action)
        return self.status()

    def figures(self) -> list[dict[str, Any]]:
        out = [figure("state", self.state)]
        if self.state == "downloading" and self.downloader is not None:
            progress = self.downloader.progress()
            out.append(figure("done", f"{progress['done']:,}/{progress['items']:,}"))
        return out

    def status(self) -> dict[str, Any]:
        progress = (
            self.downloader.progress()
            if self.downloader is not None
            else {
                "items": 0,
                "done": 0,
                "failed": 0,
                "rows": 0,
                "requests": 0,
                "current": [],
                "accounts": [],
                "daily": None,
            }
        )
        return {
            "ok": True,
            "state": self.state,
            "run": self.run_id,
            "reason": self.reason,
            "started_at": iso(self.started_at),
            **progress,
            "queued": self.queued or (self.due is not None and not self.running),
            "last": self.last,
            "runs": list(self.runs),
            "retry_at": iso(self.retry_at),
            "message": self.message,
            "greeks": self.greeks.status(),
            "backfill": self.backfills.status(),
        }

    async def backfill(self, data: dict[str, Any], touch: Callable[[], Any] | None = None) -> dict[str, Any]:
        request = Request.parse(data)
        if request.reason in STREAM_REASONS:
            self.trigger(f"stream {request.reason}", DEBOUNCE)
        if self.redis is None:
            summary = self.backfills.record(
                {
                    "id": request.id,
                    "reason": request.reason,
                    "state": "failed",
                    "message": "Redis isn't configured.",
                }
            )
        else:
            work = asyncio.create_task(self.backfills.submit(request), name="backfill")
            while not work.done():
                await asyncio.wait({work}, timeout=20.0)
                if not work.done() and touch is not None:
                    try:
                        await touch()
                    except Exception:
                        pass
            summary = work.result()
        await self.settle_pending(request, summary["state"])
        self.keeper.jobs.add(
            "backfill",
            str(summary.get("reason") or "") or None,
            summary.get("seconds"),
            id=summary.get("id"),
            state=summary.get("state"),
            **{k: count(summary.get(k)) for k in ("items", "done", "failed", "filled", "replaced")},
        )
        await self.backfills.report(summary)
        return summary

    async def run(self, stop: asyncio.Event) -> None:
        await asyncio.to_thread(self.clean_spool)
        await self.keeper.ready()
        await self.subscribe()
        idle = asyncio.create_task(self.keeper.close_when_idle(), name="history store idle")
        consumer = asyncio.create_task(self.consume(), name="history jobs") if self.js is not None else None
        backfills = (
            asyncio.create_task(self.consume_backfills(), name="history backfills")
            if self.js is not None
            else None
        )
        self.trigger("startup")
        while not stop.is_set():
            HEARTBEAT.touch()
            if not self.loaded["calendar"]:
                await self.fetch_calendar()
            if not self.greeks.running and self.due_now():
                self.start()
            elif self.greeks_due():
                self.start_greeks()
            self.wake.clear()
            waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(self.wake.wait())]
            try:
                await asyncio.wait(waiters, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()
        if consumer is not None:
            consumer.cancel()
        if backfills is not None:
            self.backfills.stop()
            backfills.cancel()
        if self.running:
            self.stop()
            try:
                await asyncio.wait_for(asyncio.shield(self.task), STOP_GRACE)
            except (TimeoutError, asyncio.CancelledError):
                log.warning("Stopped without waiting for the history run")
        if self.greeks.running:
            self.greeks.stop()
            try:
                await asyncio.wait_for(asyncio.shield(self.greeks.task), STOP_GRACE)
            except (TimeoutError, asyncio.CancelledError):
                log.warning("Stopped without waiting for the Greeks calculation")
        idle.cancel()
        await self.keeper.close()
