from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from ..config.hub import ARCHIVE_ALERT_MS
from ..config.queues import ARCHIVE_BEHIND_MS, ARCHIVE_LINGER
from ..queues.stages import Stage
from .tickfile import TickFile


class ArchiveStage(Stage):
    linger = ARCHIVE_LINGER
    behind_ms = ARCHIVE_BEHIND_MS
    alert_ms = ARCHIVE_ALERT_MS
    max_batch = 20000
    max_size = 16 * 1024 * 1024
    unit = "bytes"

    def __init__(self, root: Path | str | None, high_water: int = 128 * 1024 * 1024) -> None:
        super().__init__("ticks_file", high_water)
        self.file = TickFile(root) if root else None
        self.writing: asyncio.Future | None = None
        self.completed_days: set[date] = set()

    def put(self, item: tuple[date, bytes], size: int | None = None) -> bool:
        return super().put(item, len(item[1]) if size is None else size)

    async def handle(self, items: list[tuple[date, bytes]]) -> None:
        if self.file is None:
            return
        by_day: dict[date, list[bytes]] = defaultdict(list)
        for day, payload in items:
            by_day[day].append(payload)
        for day, payloads in by_day.items():
            if day in self.completed_days:
                continue
            self.writing = asyncio.ensure_future(asyncio.to_thread(self.file.write, day, payloads))
            await asyncio.shield(self.writing)
            self.completed_days.add(day)
        self.completed_days.clear()

    def status(self) -> dict[str, Any]:
        out = super().status()
        if self.file is not None:
            out.update(bytes_in=self.file.bytes_in, bytes_out=self.file.bytes_out)
        return out

    async def aclose(self) -> None:
        if self.writing is not None and not self.writing.done():
            await asyncio.wait({self.writing})
        if self.file is not None:
            await asyncio.to_thread(self.file.close)

    def close(self) -> None:
        if self.file is not None:
            self.file.close()
