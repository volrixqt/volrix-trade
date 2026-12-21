from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from core.marketdata import store
from core.marketdata.history import HistoryPlan
from core.messaging.messaging import (
    HISTORY_BACKFILLED,
    encode,
)
from core.scheduling.market_calendar import IST

from ..config.backfill import (
    KEEP,
    MARK_EVERY,
    PREFER_EVERY,
    SETTLE_SECONDS,
    SHOW_MERGED,
    SHOW_SKIPPED,
    WORKERS,
    WRITE_WAIT_MS,
)
from ..database.backfill import BackfillStoreMixin
from ..download.records import DONE, FAILED, iso
from ..nats.backfill import BackfillRequestsMixin
from .downloader import BackfillDownloader
from .records import MINUTE, Request, Ticket

log = logging.getLogger("volrix.history.backfill")


@dataclass
class Backfills(BackfillRequestsMixin, BackfillStoreMixin):
    nc: Any
    redis: Any
    spool: Path
    access: Any
    calendar: Callable[[], Any]
    pacers: Any
    workers: int = WORKERS
    settle: float = SETTLE_SECONDS
    write_wait_ms: int = WRITE_WAIT_MS
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    now_ms: Callable[[], int] = lambda: int(time.time() * 1000)
    today: Callable[[], date] = lambda: datetime.now(IST).date()
    clients: Any = None
    planner: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None
    state: str = "idle"
    current: Request | None = None
    downloader: BackfillDownloader | None = None
    started_at: datetime | None = None
    queued: int = 0
    waiting: int = 0
    tickets: list[Ticket] = field(default_factory=list)
    last: deque = field(default_factory=lambda: deque(maxlen=KEEP))
    mark: tuple[float, int | None] = (0.0, None)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    turn: asyncio.Event = field(default_factory=asyncio.Event)

    async def ready(self, until: int) -> None:
        deadline = until + MINUTE + self.write_wait_ms
        while True:
            mark = await self.minute_mark()
            if mark is not None and mark >= until:
                return
            if self.now_ms() >= deadline or (self.downloader is not None and self.downloader.stopping):
                return
            await self.sleep(MARK_EVERY)

    def make(self, plan: HistoryPlan) -> BackfillDownloader:
        extra = {"clients": self.clients} if self.clients is not None else {}
        return BackfillDownloader(
            plan,
            write=self.write,
            ready=self.ready,
            complete=self.landed,
            key_done=self.key_landed,
            access=self.access,
            calendar=self.calendar(),
            spool=self.spool,
            workers=self.workers,
            pacers=self.pacers.first,
            **extra,
        )

    async def settled(self, plan: HistoryPlan) -> None:
        until = max(window[2] for window in plan.windows.values()) if plan.windows else 0
        wait = (until - self.now_ms()) / 1000 + self.settle
        if wait > 0:
            await self.sleep(wait)

    def move(self) -> None:
        self.turn.set()
        self.turn = asyncio.Event()

    def ticket(self, request: Request, merged_into: str | None = None) -> Ticket:
        started = datetime.now(UTC)
        summary: dict[str, Any] = {
            "id": request.id,
            "reason": request.reason,
            "day": request.day,
            "requested": len(request.keys),
            "stream_from": request.start,
            "stream_to": request.until or None,
            "started_at": iso(started),
        }
        if merged_into is not None:
            summary["merged_into"] = merged_into
        future = asyncio.get_running_loop().create_future()
        return Ticket(request, summary, future, started, merged_into)

    async def submit(self, request: Request) -> dict[str, Any]:
        if request.day != self.today().isoformat():
            return self.record(
                {
                    "id": request.id,
                    "reason": request.reason,
                    "day": request.day,
                    "requested": len(request.keys),
                    "state": "skipped",
                    "message": "The request is for another day.",
                }
            )
        while True:
            downloader = self.downloader
            if self.tickets and downloader is not None and downloader.accepting:
                return await self.join(request, downloader)
            if not self.lock.locked():
                try:
                    async with self.lock:
                        return await self.run(request)
                finally:
                    self.move()
            turn = self.turn
            self.waiting += 1
            try:
                await turn.wait()
            finally:
                self.waiting -= 1

    async def join(self, request: Request, downloader: BackfillDownloader) -> dict[str, Any]:
        primary = self.tickets[0]
        ticket = self.ticket(request, primary.request.id)
        self.tickets.append(ticket)
        downloader.hold()
        try:
            plan, data = await self.plan(request)
            await self.planned(ticket, data)
            if not data.get("ok"):
                return self.close(ticket, FAILED, data.get("error"))
            if plan is None or not plan.items:
                return self.close(ticket, DONE, figures={"items": 0, "rows": 0})
            await self.unplanned(request, plan)
            ticket.state = "waiting"
            await self.settled(plan)
            if ticket.closed:
                return ticket.future.result()
            await downloader.merge(ticket, plan, front=request.id != primary.request.id)
            log.info(
                "Backfill %s (%s) merged into %s: %d instrument(s)",
                request.id,
                request.reason,
                primary.request.id,
                ticket.items,
            )
            if not ticket.left:
                return self.close(ticket, DONE, figures=downloader.figures(ticket))
        finally:
            downloader.release()
        return await ticket.future

    async def planned(self, ticket: Ticket, data: dict[str, Any]) -> None:
        skipped = [entry for entry in data.get("skipped") or [] if isinstance(entry, list) and len(entry) > 1]
        if not data.get("ok") and skipped:
            await self.skip_keys(ticket.request, [key for key, _ in skipped])
        reasons: dict[str, int] = {}
        for _, reason in skipped:
            reasons[str(reason)] = reasons.get(str(reason), 0) + 1
        ticket.summary["unplanned"] = skipped[:SHOW_SKIPPED]
        ticket.summary["skipped_reasons"] = reasons
        ticket.summary["warnings"] = list(data.get("warnings") or [])[:20]

    async def run(self, request: Request) -> dict[str, Any]:
        ticket = self.ticket(request)
        self.tickets = [ticket]
        self.current = request
        self.started_at = ticket.started
        self.state = "planning"
        downloader: BackfillDownloader | None = None
        try:
            if request.day != self.today().isoformat():
                return self.close(ticket, "skipped", "The request is for another day.")
            plan, data = await self.plan(request)
            await self.planned(ticket, data)
            if not data.get("ok"):
                return self.close(ticket, FAILED, data.get("error"))
            if plan is None or not plan.items:
                return self.close(ticket, DONE, figures={"items": 0, "rows": 0})
            await self.unplanned(request, plan)
            self.state = "waiting"
            ticket.state = "waiting"
            await self.settled(plan)
            self.state = "fetching"
            downloader = self.downloader = self.make(plan)
            downloader.first = frozenset(await self.first_keys())
            await downloader.merge(ticket, plan, front=False)
            self.move()
            log.info("Backfill %s (%s): %d instrument(s)", request.id, request.reason, ticket.items)
            watcher = asyncio.create_task(self.watch_first(downloader), name="backfill first keys")
            try:
                result = await downloader.run()
            finally:
                watcher.cancel()
            await self.after(downloader.drain())
            for each in list(self.tickets):
                self.close(each, result["state"], result.get("message"), downloader.figures(each))
            return ticket.future.result()
        except asyncio.CancelledError:
            for each in self.tickets:
                if not each.closed:
                    each.future.cancel()
            raise
        except Exception as exc:
            log.exception("Backfill %s failed", request.id)
            message = f"The backfill failed ({type(exc).__name__})."
            for each in list(self.tickets):
                figures = downloader.figures(each) if downloader is not None else None
                self.close(each, FAILED, message, figures)
            return ticket.future.result()
        finally:
            self.state = "idle"
            self.current = None
            self.downloader = None
            self.tickets = []

    async def watch_first(self, downloader: BackfillDownloader) -> None:
        while not downloader.closed and not downloader.stopping:
            await asyncio.sleep(PREFER_EVERY)
            keys = await self.first_keys()
            if keys != downloader.first:
                moved = downloader.prefer(keys)
                if moved:
                    log.info("Backfill: %d instrument(s) that strategies read moved to the front", moved)

    async def unplanned(self, request: Request, plan: HistoryPlan) -> None:
        planned = {item.key for item in plan.items if item.key in plan.windows}
        await self.skip_keys(request, [key for key, _, _ in request.keys if key not in planned])

    async def key_landed(self, key: str, tickets: list[Ticket], failed: bool = False) -> None:
        await self.finish_key(key, [ticket.request for ticket in tickets], failed)

    async def landed(
        self, finished: list[tuple[Ticket, dict[str, Any]]], spans: dict[str, list[int]]
    ) -> None:
        await self.after(spans)
        for ticket, figures in finished:
            message = (
                ticket.errors[0]["message"] if ticket.failed and not ticket.done and ticket.errors else None
            )
            self.close(ticket, DONE, message, figures)

    async def after(self, windows: dict[str, list[int]]) -> None:
        if not windows:
            return
        day = self.today()
        try:
            await store.add_greeks_redo(
                self.redis, day, [(exchange, span[0], span[1]) for exchange, span in windows.items()]
            )
        except Exception as exc:
            log.warning("Couldn't ask the Greeks worker to recalculate (%s)", type(exc).__name__)
            return
        await self.nc.publish(HISTORY_BACKFILLED, encode({"day": day.isoformat(), "windows": windows}))

    def close(
        self,
        ticket: Ticket,
        state: str,
        message: str | None = None,
        figures: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if ticket.closed:
            return ticket.future.result()
        summary = {**ticket.summary, **(figures or {}), "state": state}
        if message is not None or figures is not None:
            summary["message"] = message
        if ticket.merged_into is None:
            others = [each for each in self.tickets if each is not ticket]
            summary["merged"] = len(others)
            summary["merged_requests"] = [each.brief() for each in others[:SHOW_MERGED]]
        ticket.state = state
        summary = self.record(summary, ticket.started)
        ticket.future.set_result(summary)
        return summary

    def record(self, summary: dict[str, Any], started: datetime | None = None) -> dict[str, Any]:
        finished = datetime.now(UTC)
        summary["finished_at"] = iso(finished)
        if started is not None:
            summary["seconds"] = round((finished - started).total_seconds(), 1)
        summary.setdefault("state", DONE)
        self.last.appendleft(summary)
        log.info(
            "Backfill %s (%s) %s: %s of %s instrument(s), %s minute(s) filled, %s replaced in %s s",
            summary.get("id"),
            summary.get("reason"),
            summary["state"],
            summary.get("done", 0),
            summary.get("items", 0),
            summary.get("filled", 0),
            summary.get("replaced", 0),
            summary.get("seconds"),
        )
        return summary

    def stop(self) -> None:
        if self.downloader is not None:
            self.downloader.stop("Stopped.")

    def status(self) -> dict[str, Any]:
        current = None
        if self.current is not None:
            others = self.tickets[1:]
            current = {
                "id": self.current.id,
                "reason": self.current.reason,
                "requested": len(self.current.keys),
                "to": self.current.until or None,
                "started_at": iso(self.started_at),
                **(self.downloader.progress() if self.downloader is not None else {}),
                "merged": len(others),
                "merged_requests": [each.brief() for each in others[:SHOW_MERGED]],
            }
        return {
            "state": self.state,
            "current": current,
            "queued": self.queued + self.waiting,
            "last": list(self.last),
        }
