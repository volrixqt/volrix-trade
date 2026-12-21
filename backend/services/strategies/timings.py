from __future__ import annotations

import json
import logging
from typing import Any

from ...database import strategy_timings as queries

log = logging.getLogger("volrix.strategies")

KEEP_TIMINGS = 120
TIMINGS_TTL = 2 * 86400
OFFSETS = ("received_ms", "started_ms", "done_ms")
MAX_ROWS = 64


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _rows(value: Any) -> list[list[Any]]:
    out = []
    for row in value if isinstance(value, list) else []:
        if not isinstance(row, list | tuple) or len(row) != 3:
            continue
        began, took = _int(row[1]), _int(row[2])
        if began is None or took is None:
            continue
        out.append([str(row[0])[:24], began, took])
    return out[:MAX_ROWS]


def clean_timing(timing: Any) -> dict[str, Any] | None:
    if not isinstance(timing, dict):
        return None
    minute = _int(timing.get("minute"))
    if minute is None:
        return None
    out: dict[str, Any] = {"minute": minute}
    for name in OFFSETS:
        value = _int(timing.get(name))
        if value is not None:
            out[name] = value
    for name in ("stages", "legs"):
        rows = _rows(timing.get(name))
        if rows:
            out[name] = rows
    return out


async def keep_timing(redis, strategy_id: int, timing: Any) -> None:
    entry = clean_timing(timing)
    if redis is None or entry is None:
        return
    try:
        await queries.push_timing(
            redis, strategy_id, json.dumps(entry, separators=(",", ":")), KEEP_TIMINGS, TIMINGS_TTL
        )
    except Exception as exc:
        log.warning("Couldn't keep strategy %s's minute timing (%s)", strategy_id, type(exc).__name__)


async def recent_timings(redis, strategy_id: int, count: int) -> list[dict[str, Any]]:
    if redis is None or count <= 0:
        return []
    try:
        raw = await queries.recent_timings(redis, strategy_id, min(count, KEEP_TIMINGS))
    except Exception as exc:
        log.warning("Couldn't read strategy %s's minute timings (%s)", strategy_id, type(exc).__name__)
        return []
    out = []
    for item in raw:
        try:
            entry = clean_timing(json.loads(item))
        except (TypeError, ValueError):
            continue
        if entry is not None:
            out.append(entry)
    return out
