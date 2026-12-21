from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..shared.history import Row, candle, last_moment, optional


def params(start: date, end: date, oi: bool, until: datetime | None = None) -> dict[str, str]:
    to = last_moment(end, until).strftime("%Y-%m-%d %H:%M:%S")
    values = {"from": f"{start.isoformat()} 00:00:00", "to": to}
    if oi:
        values["oi"] = "1"
    return values


def parse(data: Any, oi: bool) -> list[Row]:
    rows = data.get("candles") if isinstance(data, dict) else None
    out = []
    for raw in rows if isinstance(rows, list) else []:
        row = candle(raw)
        if row is None:
            continue
        if oi and len(raw) > 6:
            row = (*row[:6], optional(raw[6]))
        out.append(row)
    return out
