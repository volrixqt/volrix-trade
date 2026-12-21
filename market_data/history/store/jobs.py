from __future__ import annotations

import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime
from itertools import count
from typing import Any

from core.scheduling.market_calendar import IST

RECENT = 20


def _now() -> datetime:
    return datetime.now(IST)


class Jobs:
    def __init__(self, keep: int = RECENT) -> None:
        self.running: dict[int, dict[str, Any]] = {}
        self.recent: deque[dict[str, Any]] = deque(maxlen=keep)
        self.day = _now().date()
        self.totals: dict[str, dict[str, Any]] = {}
        self._ids = count()

    @contextmanager
    def track(self, job: str, reason: str | None = None, keep: bool = True):
        number = next(self._ids)
        entry: dict[str, Any] = {
            "job": job,
            "reason": reason,
            "started_at": _now().isoformat(timespec="seconds"),
        }
        self.running[number] = entry
        began = time.monotonic()
        try:
            yield entry
        except BaseException as exc:
            entry.setdefault("error", type(exc).__name__)
            raise
        finally:
            self.running.pop(number, None)
            entry["seconds"] = round(time.monotonic() - began, 2)
            self.done(entry, keep and not entry.pop("quiet", False))

    def add(self, job: str, reason: str | None, seconds: float | None, keep: bool = True, **detail: Any) -> None:
        self.done({"job": job, "reason": reason, "seconds": seconds, **detail}, keep)

    def done(self, entry: dict[str, Any], keep: bool = True) -> None:
        today = _now().date()
        if today != self.day:
            self.day, self.totals = today, {}
        total = self.totals.setdefault(entry["job"], {"count": 0, "seconds": 0.0})
        total["count"] += 1
        total["seconds"] = round(total["seconds"] + float(entry.get("seconds") or 0), 2)
        if keep:
            self.recent.appendleft(entry)

    def status(self) -> dict[str, Any]:
        return {
            "running": list(self.running.values()),
            "recent": list(self.recent),
            "today": {job: dict(total) for job, total in sorted(self.totals.items())},
        }
