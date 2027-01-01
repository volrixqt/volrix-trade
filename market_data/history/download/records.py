from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from brokers.network.route import Route
from brokers.shared.base import (
    Session,
)
from core.marketdata.history import WorkItem
from core.marketdata.ticks import source_name
from core.scheduling.market_calendar import IST

DONE = "done"
STOPPED = "stopped"
FAILED = "failed"


class AccessUnavailable(Exception):
    pass


class Stopped(Exception):
    pass


@dataclass(frozen=True)
class Grant:
    broker: str
    credentials: dict[str, str]
    session: Session
    route: Route | None = None


Access = Callable[[int, bool], Awaitable[Grant]]
Ingest = Callable[[str, list[list[Any]]], Awaitable[dict[str, Any]]]


@dataclass
class Account:
    id: int
    broker: str
    label: str
    pacer: Any
    client: Any = None
    http: Any = None
    grant: Grant | None = None
    retired: list[Any] = field(default_factory=list)
    generation: int = 0
    refreshed: bool = False
    disabled: str | None = None
    earliest: date | None = None
    daily_earliest: date | None = None
    failures: int = 0
    limited: int = 0
    pauses: int = 0
    gate: asyncio.Lock = field(default_factory=asyncio.Lock)
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    rows: int = 0
    items: int = 0
    queued: int = 0
    signed_out: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def source(self) -> str:
        return source_name(self.broker, self.id)

    def earliest_of(self, daily: bool = False) -> date | None:
        return self.daily_earliest if daily else self.earliest

    def set_earliest(self, day: date, daily: bool = False) -> None:
        if daily:
            self.daily_earliest = day
        else:
            self.earliest = day

    def can_serve(self, day: date, daily: bool = False) -> bool:
        earliest = self.earliest_of(daily)
        return self.disabled is None and (earliest is None or day >= earliest)

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "broker": self.broker,
            "label": self.label,
            "requests": self.pacer.calls,
            "rows": self.rows,
            "items": self.items,
            "disabled": self.disabled,
        }


class Turn:
    def __init__(self, account: Account) -> None:
        self.account = account
        self.pauses = account.pauses

    async def acquire(self) -> None:
        account = self.account
        async with account.turn:
            while True:
                async with account.gate:
                    pass
                await account.pacer.acquire()
                if not account.gate.locked():
                    break
            self.pauses = account.pauses


@dataclass
class Result:
    item: WorkItem
    rows: list[tuple[int, int, int, int, int, int, int | None, str]]
    sources: dict[int, int]
    source: str
    start: date | None = None

    @property
    def first(self) -> date:
        return self.start or self.item.start

    @property
    def fetched(self) -> bool:
        return self.first <= self.item.end


@dataclass
class Chunk:
    name: str
    path: Path
    results: list[Result] = field(default_factory=list)
    rows: int = 0
    opened: float = 0.0


class ItemFailed(Exception):
    pass


def iso(moment: datetime | None) -> str | None:
    return moment.astimezone(IST).isoformat(timespec="seconds") if moment else None
