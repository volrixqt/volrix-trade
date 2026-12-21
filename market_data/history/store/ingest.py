from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

from core.marketdata.ticks import split_key

from ..database.daily import DailyChunkItem
from ..database.store import ChunkError, ChunkItem

log = logging.getLogger("volrix.history")

CHUNK_NAME = re.compile(r"chunk-[A-Za-z0-9_.-]+\.csv")
DAILY_NAME = re.compile(r"daily-[A-Za-z0-9_.-]+\.csv")


def parse_items(raw: Any) -> list[ChunkItem]:
    if not isinstance(raw, list):
        raise ChunkError("The chunk has no item list.")
    items = []
    for entry in raw:
        try:
            key, start, end, rows, source = entry
            split_key(str(key))
            item = ChunkItem(
                str(key), date.fromisoformat(str(start)), date.fromisoformat(str(end)), int(rows), str(source)
            )
        except (TypeError, ValueError):
            raise ChunkError(f"Bad chunk item {entry!r}.") from None
        if item.start > item.end:
            raise ChunkError(f"{item.key}: the range starts after it ends.")
        items.append(item)
    return items


def parse_daily_items(raw: Any) -> list[DailyChunkItem]:
    if not isinstance(raw, list):
        raise ChunkError("The daily chunk has no item list.")
    items = []
    for entry in raw:
        try:
            key, start, end, rows = entry
            split_key(str(key))
            item = DailyChunkItem(
                str(key), date.fromisoformat(str(start)), date.fromisoformat(str(end)), int(rows)
            )
        except (TypeError, ValueError):
            raise ChunkError(f"Bad daily chunk item {entry!r}.") from None
        if item.start > item.end:
            raise ChunkError(f"{item.key}: the range starts after it ends.")
        items.append(item)
    return items


def chunk_path(name: Any, spool: Path) -> Path | None:
    if name is None:
        return None
    if not isinstance(name, str) or not CHUNK_NAME.fullmatch(name):
        raise ChunkError("Bad chunk file name.")
    path = spool / name
    if not path.is_file():
        raise ChunkError(f"The chunk file {name} doesn't exist.")
    return path


def daily_chunk_path(name: Any, spool: Path) -> Path | None:
    if name is None:
        return None
    if not isinstance(name, str) or not DAILY_NAME.fullmatch(name):
        raise ChunkError("Bad daily chunk file name.")
    path = spool / name
    if not path.is_file():
        raise ChunkError(f"The daily chunk file {name} doesn't exist.")
    return path


class IngestMixin:
    async def ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.jobs.track("ingest", None, keep=False) as job:
            job["run"] = payload.get("run")
            reply = await self.store_chunk(payload)
            job.update(rows=reply.get("rows"), error=reply.get("error"))
        return reply

    async def store_chunk(self, payload: dict[str, Any]) -> dict[str, Any]:
        store = await self.ready()
        if store is None:
            return {"ok": False, "error": "The history store isn't open."}
        try:
            items = parse_items(payload.get("items"))
            path = chunk_path(payload.get("file"), self.spool)
            if path is None and any(item.rows for item in items):
                raise ChunkError("The chunk file is missing.")
            rows = await asyncio.to_thread(store.ingest, path, items)
        except ChunkError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            log.exception("Couldn't ingest history chunk %s", payload.get("file"))
            return {"ok": False, "error": f"The chunk couldn't be stored ({type(exc).__name__}: {exc})"[:300]}
        return {"ok": True, "rows": rows}

    async def daily_ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.jobs.track("daily ingest", None, keep=False) as job:
            job["run"] = payload.get("run")
            reply = await self.store_daily_chunk(payload)
            job.update(rows=reply.get("rows"), error=reply.get("error"))
        return reply

    async def store_daily_chunk(self, payload: dict[str, Any]) -> dict[str, Any]:
        store = await self.ready()
        if store is None:
            return {"ok": False, "error": "The history store isn't open."}
        try:
            items = parse_daily_items(payload.get("items"))
            path = daily_chunk_path(payload.get("file"), self.spool)
            if path is None and any(item.rows for item in items):
                raise ChunkError("The daily chunk file is missing.")
            rows = await asyncio.to_thread(store.ingest_daily, path, items)
        except ChunkError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            log.exception("Couldn't ingest daily chunk %s", payload.get("file"))
            return {
                "ok": False,
                "error": f"The daily chunk couldn't be stored ({type(exc).__name__}: {exc})"[:300],
            }
        return {"ok": True, "rows": rows}
