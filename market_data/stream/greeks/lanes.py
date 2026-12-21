from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

from core.greeks.book import Book, BookState

LIVE = "minute"
LOAD = "load"
REPLAY = "replay"
CALENDAR = "calendar"


@dataclass(slots=True)
class Lane:
    exchange: str
    executor: ThreadPoolExecutor
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    book: Book | None = None
    contracts: tuple | None = None
    requested: tuple | None = None
    load_failed: bool = False
    computed: int = 0
    last: int = 0
    day: date | None = None
    snapshots: dict[int, BookState] = field(default_factory=dict)
    task: asyncio.Task | None = None
    replaying: bool = False
    busy: bool = False
