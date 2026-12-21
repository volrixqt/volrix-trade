from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from datetime import date

from core.marketdata import store
from core.marketdata.ticks import Candle

from ..backfill.records import Request
from ..config.backfill import MARK_EVERY

log = logging.getLogger("volrix.history")


class PendingMixin:
    async def settle_pending(self, request: Request, state: str) -> None:
        if self.redis is None or request.part is None:
            return
        try:
            await store.clear_backfill(
                self.redis,
                date.fromisoformat(request.day),
                f"{request.id}:{request.part}",
                fail_pending=state not in ("done", "skipped"),
            )
        except Exception as exc:
            log.warning("Couldn't clear the pending backfill %s (%s)", request.id, type(exc).__name__)


class BackfillStoreMixin:
    async def minute_mark(self) -> int | None:
        checked, value = self.mark
        if time.monotonic() - checked < MARK_EVERY and value is not None:
            return value
        try:
            value = await store.minute_mark(self.redis)
        except Exception:
            value = None
        self.mark = (time.monotonic(), value)
        return value

    async def write(
        self, key: str, candles: list[Candle], first: int, start: int, until: int
    ) -> tuple[int, int]:
        if not candles:
            return 0, 0
        return await store.backfill(self.redis, key, candles, first, start, until)

    async def finish_key(self, key: str, requests: Iterable[Request], failed: bool = False) -> None:
        by_day: dict[str, list[str]] = {}
        for request in requests:
            if request.part is not None:
                by_day.setdefault(request.day, []).append(f"{request.id}:{request.part}")
        settle = store.backfill_failed if failed else store.backfill_done
        for day, fields in by_day.items():
            try:
                await settle(self.redis, date.fromisoformat(day), fields, key)
            except Exception as exc:
                log.warning("Couldn't mark %s as backfilled (%s)", key, type(exc).__name__)

    async def skip_keys(self, request: Request, keys: list[str]) -> None:
        if request.part is None or not keys:
            return
        try:
            await store.backfill_skipped(
                self.redis, date.fromisoformat(request.day), f"{request.id}:{request.part}", keys
            )
        except Exception as exc:
            log.warning("Couldn't mark the skipped keys of %s (%s)", request.id, type(exc).__name__)

    async def first_keys(self) -> set[str]:
        try:
            return await store.backfill_first(self.redis, self.today())
        except Exception:
            return set()
