from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

from ..config.store import CATALOG_IDLE, IDLE_CHECK, IDLE_CLOSE, REOPEN_AFTER, RUN_HOLD
from ..database.files import catalogs
from ..database.store import HistoryStore

log = logging.getLogger("volrix.history")


class StoreMixin:
    def run_started(self) -> None:
        self.run_since = time.monotonic()

    def run_finished(self) -> None:
        self.run_since = None

    def running(self) -> bool:
        return self.run_since is not None and time.monotonic() - self.run_since < RUN_HOLD

    async def close_if_idle(self) -> bool:
        if self.running():
            return False
        return await asyncio.to_thread(self.store.close_if_idle, IDLE_CLOSE)

    async def ready(self) -> HistoryStore | None:
        if self.store.is_open:
            return self.store
        async with self._lock:
            if self.store.is_open:
                return self.store
            if time.monotonic() - self._tried < REOPEN_AFTER:
                return None
            self._tried = time.monotonic()
            try:
                await asyncio.to_thread(self.store.open)
            except Exception:
                log.exception("Couldn't open the history store at %s", self.store.path)
                return None
            log.info(
                "History store open at %s (memory limit %s, %d threads)",
                self.store.path,
                self.store.memory_limit,
                self.store.threads,
            )
        return self.store

    async def close(self) -> None:
        await asyncio.to_thread(self.store.close)

    async def close_when_idle(self) -> None:
        while True:
            await asyncio.sleep(IDLE_CHECK)
            try:
                if await self.close_if_idle():
                    log.info("Closed the history store after %d minutes without use", int(IDLE_CLOSE // 60))
            except Exception:
                log.exception("Couldn't close the idle history store")
            try:
                catalogs().drop_idle(CATALOG_IDLE)
            except Exception:
                log.exception("Couldn't drop the idle instrument catalog")

    async def keep_candles(self) -> bool:
        return (await self.settings()).keep_candles

    def schedule_trim(self, store: HistoryStore | None, reason: str, straddles_only: bool = False):
        return self.trimmer.schedule(
            self.redis,
            store,
            straddles_only,
            refill=None if straddles_only else self.request_refill,
            jobs=self.jobs,
            reason=reason,
            keep_candles=self.keep_candles,
        )

    async def request_refill(self) -> None:
        if self.refill is not None:
            self.refill()

    async def run_reported(self, summary: dict[str, Any]) -> None:
        self.run_finished()
        self.jobs.add(
            "download",
            str(summary.get("reason") or "") or None,
            seconds_between(summary.get("started_at"), summary.get("finished_at")),
            run=summary.get("run"),
            state=summary.get("state"),
            **{k: count(summary.get(k)) for k in ("items", "done", "failed", "rows")},
        )
        if str(summary.get("state") or "") == "done" and not count(summary.get("failed")):
            self.schedule_trim(await self.ready(), "run finished")


def seconds_between(start: Any, end: Any) -> float | None:
    try:
        return round(
            (datetime.fromisoformat(str(end)) - datetime.fromisoformat(str(start))).total_seconds(), 1
        )
    except (TypeError, ValueError):
        return None


def count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
