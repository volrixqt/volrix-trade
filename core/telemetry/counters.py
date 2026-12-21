from __future__ import annotations

import re
import time
from bisect import bisect_left
from collections.abc import Callable
from typing import Any

OPS = (
    "place_order",
    "modify_order",
    "cancel_order",
    "order_book",
    "positions",
    "funds",
    "quotes",
    "history",
    "login",
    "other",
)
ERRORS = ("timeout", "unreachable", "rate_limited", "session_expired", "rejected", "other")
BOUNDS_MS = (25, 50, 100, 200, 300, 500, 750, 1000, 2000, 5000)
BUCKETS = len(BOUNDS_MS) + 1
UNTIMED_ERRORS = frozenset({"timeout", "unreachable"})
UNTIMED_BROKERS = frozenset({"paper"})
HOUR = 3600
KEEP_HOURS = 26
NAME = re.compile(r"^[a-z0-9_]{1,32}$")


def bucket_of(ms: float) -> int:
    return bisect_left(BOUNDS_MS, ms)


def hour_of(epoch: float) -> int:
    return int(epoch) // HOUR * HOUR


class Calls:
    __slots__ = ("count", "errors", "buckets")

    def __init__(self) -> None:
        self.count = 0
        self.errors = [0] * len(ERRORS)
        self.buckets = [0] * BUCKETS

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "errors": dict(zip(ERRORS, self.errors, strict=True)),
            "buckets": list(self.buckets),
        }


class Hour:
    __slots__ = ("calls",)

    def __init__(self) -> None:
        self.calls: dict[tuple[str, str], Calls] = {}

    def entry(self, broker: str, op: str) -> Calls:
        key = (broker, op)
        found = self.calls.get(key)
        if found is None:
            found = self.calls[key] = Calls()
        return found

    def empty(self) -> bool:
        return not self.calls

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": [{"broker": b, "op": o, **c.to_dict()} for (b, o), c in sorted(self.calls.items())],
        }

    def add(self, data: dict[str, Any]) -> None:
        for row in _rows(data.get("calls")):
            broker, op = row.get("broker"), row.get("op")
            if not _named(broker) or op not in OPS:
                continue
            entry = self.entry(broker, op)
            entry.count += _count(row.get("count"))
            errors = row.get("errors") if isinstance(row.get("errors"), dict) else {}
            for index, name in enumerate(ERRORS):
                entry.errors[index] += _count(errors.get(name))
            buckets = row.get("buckets")
            if isinstance(buckets, list) and len(buckets) == BUCKETS:
                for index, value in enumerate(buckets):
                    entry.buckets[index] += _count(value)


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _named(value: Any) -> bool:
    return isinstance(value, str) and NAME.match(value) is not None


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


class Recorder:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.enabled = False
        self.hours: dict[int, Hour] = {}

    def _hour(self) -> Hour:
        key = hour_of(self.clock())
        found = self.hours.get(key)
        if found is None:
            found = self.hours[key] = Hour()
            if len(self.hours) > KEEP_HOURS:
                for old in sorted(self.hours)[: len(self.hours) - KEEP_HOURS]:
                    del self.hours[old]
        return found

    def call(self, broker: str, op: str, seconds: float, error: str | None = None) -> None:
        if not self.enabled:
            return
        try:
            entry = self._hour().entry(broker, op if op in OPS else "other")
            entry.count += 1
            if error is not None:
                entry.errors[ERRORS.index(error if error in ERRORS else "other")] += 1
            if error in UNTIMED_ERRORS or broker in UNTIMED_BROKERS:
                return
            entry.buckets[bucket_of(seconds * 1000.0)] += 1
        except Exception:
            pass

    def set_enabled(self, on: bool) -> None:
        enabled = bool(on)
        if not enabled:
            self.hours.clear()
        self.enabled = enabled

    def clear(self) -> None:
        self.hours.clear()

    def take(self, before: int) -> list[dict[str, Any]]:
        out = []
        for start in sorted(key for key in self.hours if key < before):
            hour = self.hours.pop(start)
            if not hour.empty():
                out.append({"start": start, **hour.to_dict()})
        return out


RECORDER = Recorder()
