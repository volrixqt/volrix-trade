from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from datetime import date
from pathlib import Path
from typing import Any

from ..database.store import ChunkError, GreekUnit

log = logging.getLogger("volrix.history")

UNIT_ID = re.compile(r"[a-f0-9]{8,32}")
MAX_SKIP = 1000
MAX_BUSY = 100_000


def greek_output(unit_id: str, name: Any, spool: Path, prefix: str = "greeks") -> Path | None:
    if name is None:
        return None
    if name != f"{prefix}-out-{unit_id}.csv":
        raise ChunkError(f"Bad {prefix.capitalize()} file name.")
    path = spool / name
    if not path.is_file():
        raise ChunkError(f"The {prefix.capitalize()} file {name} doesn't exist.")
    return path


def parse_skip(raw: Any) -> list[tuple[str, str, date, date]]:
    out = []
    for entry in raw if isinstance(raw, list) else []:
        try:
            segment, name, start, end = entry
            out.append(
                (str(segment), str(name), date.fromisoformat(str(start)), date.fromisoformat(str(end)))
            )
        except (TypeError, ValueError):
            continue
    return out[:MAX_SKIP]


def parse_busy(raw: Any) -> list[str]:
    return [str(key) for key in raw[:MAX_BUSY]] if isinstance(raw, list) else []


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class GreeksStoreMixin:
    async def greeks_next(self, payload: dict[str, Any]) -> dict[str, Any]:
        store = await self.ready()
        if store is None:
            return {"ok": False, "error": "The history store isn't open."}
        if not (await self.settings()).greeks:
            return {"ok": True, "unit": None, "pending": 0}
        folder = self.spool
        skip = parse_skip(payload.get("skip"))
        busy = parse_busy(payload.get("busy"))

        def work() -> tuple[GreekUnit | None, int, int]:
            ranges = store.greek_ranges(skip, busy)
            if not ranges:
                return None, 0, 0
            unit = store.issue_greek_unit(secrets.token_hex(6), *ranges[0])
            path = folder / unit.input_name
            try:
                rows = store.export_greeks(unit, path)
            except Exception:
                path.unlink(missing_ok=True)
                raise
            return unit, len(ranges) - 1, rows

        began = time.monotonic()
        try:
            unit, pending, rows = await asyncio.to_thread(work)
        except Exception as exc:
            log.exception("Couldn't export a Greeks unit")
            return {
                "ok": False,
                "error": f"The Greeks unit couldn't be exported ({type(exc).__name__}: {exc})"[:300],
            }
        if unit is not None:
            self.jobs.add(
                "greeks export",
                f"{unit.segment} {unit.name}",
                round(time.monotonic() - began, 2),
                unit=unit.id,
                start=unit.start.isoformat(),
                end=unit.end.isoformat(),
                rows=rows,
                pending=pending,
            )
        return {"ok": True, "unit": unit.to_dict() if unit else None, "pending": pending}

    async def greeks_ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        store = await self.ready()
        if store is None:
            return {"ok": False, "error": "The history store isn't open."}
        folder = self.spool
        unit_id = str(payload.get("id") or "")
        try:
            if not UNIT_ID.fullmatch(unit_id):
                raise ChunkError("Bad Greeks unit id.")
            unit = await asyncio.to_thread(store.greek_unit, unit_id)
            if unit is None:
                raise ChunkError(f"Unknown Greeks unit {unit_id}.")
            if (payload.get("segment"), payload.get("name")) != (unit.segment, unit.name) or (
                payload.get("start"),
                payload.get("end"),
            ) != (unit.start.isoformat(), unit.end.isoformat()):
                raise ChunkError("The Greeks unit doesn't match the one handed out.")
            path = greek_output(unit_id, payload.get("file"), folder)
            if path is None and _count(payload.get("rows")):
                raise ChunkError("The Greeks file is missing.")
            straddles = greek_output(unit_id, payload.get("straddles"), folder, "straddles")
            if straddles is None and _count(payload.get("straddle_rows")):
                raise ChunkError("The Straddles file is missing.")
            began = time.monotonic()
            rows, stale = await asyncio.to_thread(store.ingest_greeks, unit, path, straddles)
            self.jobs.add(
                "greeks store",
                f"{unit.segment} {unit.name}",
                round(time.monotonic() - began, 2),
                unit=unit.id,
                start=unit.start.isoformat(),
                end=unit.end.isoformat(),
                rows=rows,
                stale=stale,
            )
        except ChunkError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            log.exception("Couldn't store Greeks unit %s", unit_id)
            return {
                "ok": False,
                "error": f"The Greeks couldn't be stored ({type(exc).__name__}: {exc})"[:300],
            }
        (folder / unit.input_name).unlink(missing_ok=True)
        self.schedule_trim(store, "greeks stored", straddles_only=True)
        if stale:
            log.info(
                "Greeks unit %s (%s %s) is stale: candles changed meanwhile", unit_id, unit.name, unit.start
            )
        return {"ok": True, "rows": rows, "stale": stale}
