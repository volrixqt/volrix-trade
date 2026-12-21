from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from core.marketdata.history import WorkItem
from core.marketdata.ticks import SEGMENT_EXCHANGE, Candle, split_key

from ..config.backfill import SHOW_KEYS
from ..download.records import Result

MINUTE = 60_000
FETCHING: contextvars.ContextVar[Entry | None] = contextvars.ContextVar("backfill_entry", default=None)


@dataclass(frozen=True)
class Window:
    first: int
    start: int
    until: int

    def union(self, other: Window) -> Window:
        return Window(
            min(self.first, other.first), min(self.start, other.start), max(self.until, other.until)
        )


@dataclass
class Request:
    id: str
    reason: str
    day: str
    keys: list[tuple[str, int, int]]
    at: str | None = None
    part: int | None = None

    @classmethod
    def parse(cls, data: dict[str, Any]) -> Request:
        keys = []
        for entry in data.get("keys") or []:
            try:
                key, start, until = entry
                split_key(str(key))
                keys.append((str(key), int(start), int(until)))
            except (TypeError, ValueError):
                continue
        return cls(
            id=str(data.get("id") or "")[:40],
            reason=str(data.get("reason") or "start")[:40],
            day=str(data.get("day") or ""),
            keys=keys,
            at=data.get("at"),
            part=data.get("part") if isinstance(data.get("part"), int) else None,
        )

    @property
    def start(self) -> int | None:
        return min((start for _, start, _ in self.keys), default=None)

    @property
    def until(self) -> int:
        return max((until for _, _, until in self.keys), default=0)


@dataclass(eq=False)
class Ticket:
    request: Request
    summary: dict[str, Any]
    future: asyncio.Future
    started: datetime
    merged_into: str | None = None
    state: str = "planning"
    items: int = 0
    left: int = 0
    done: int = 0
    failed: int = 0
    fetched: int = 0
    filled: int = 0
    replaced: int = 0
    calls: dict[int, int] = field(default_factory=dict)
    sources: dict[int, list[int]] = field(default_factory=dict)
    spans: dict[str, list[int]] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def closed(self) -> bool:
        return self.future.done()

    def brief(self) -> dict[str, Any]:
        request = self.request
        state = self.future.result()["state"] if self.closed and not self.future.cancelled() else self.state
        return {
            "id": request.id,
            "reason": request.reason,
            "requested": len(request.keys),
            "stream_from": request.start,
            "stream_to": request.until or None,
            "keys": [list(key) for key in request.keys[:SHOW_KEYS]],
            "state": state,
            "items": self.items,
            "done": self.done,
            "failed": self.failed,
        }


@dataclass(eq=False)
class Entry:
    item: WorkItem
    window: Window
    owners: list[tuple[Ticket, Window]] = field(default_factory=list)
    calls: dict[int, int] = field(default_factory=dict)
    lead: int | None = None
    failed: bool = False


class Counted:
    def __init__(self, lane: Any, account_id: int) -> None:
        self.lane = lane
        self.account_id = account_id

    @property
    def calls(self) -> int:
        return self.lane.calls

    async def acquire(self) -> None:
        await self.lane.acquire()
        entry = FETCHING.get()
        if entry is not None:
            entry.calls[self.account_id] = entry.calls.get(self.account_id, 0) + 1


def widen(spans: dict[str, list[int]], exchange: str, window: Window) -> None:
    span = spans.setdefault(exchange, [window.first, window.until])
    span[0] = min(span[0], window.first)
    span[1] = max(span[1], window.until)


def add_up(into: dict[int, int], counts: dict[int, int]) -> None:
    for key, count in counts.items():
        into[key] = into.get(key, 0) + count


def exchange_of(key: str) -> str:
    return SEGMENT_EXCHANGE[split_key(key)[0]]


def moment(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def to_candle(key: str, row: tuple, source: str) -> Candle:
    minute, open_, high, low, close, volume, oi, _ = row
    return Candle(key, minute, open_, high, low, close, volume, oi, 0, source, True, False, True)


Writer = Callable[[str, list[Candle], int, int, int], Awaitable[tuple[int, int]]]
Ready = Callable[[int], Awaitable[None]]
KeyDone = Callable[[str, list[Ticket], bool], Awaitable[None]]
Complete = Callable[[list[tuple[Ticket, dict[str, Any]]], dict[str, list[int]]], Awaitable[None]]
Job = tuple[Entry, Result | None, str | None]
