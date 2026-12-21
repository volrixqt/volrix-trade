from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

from ..shared.base import IST, BrokerError
from ..shared.history import HistoryItem, Row, candle, optional

URL = "https://api.upstox.com/v3/historical-candle"


def key_of(item: HistoryItem) -> str:
    if "|" not in item.token:
        raise BrokerError(f"Upstox has no instrument key for {item.symbol or item.key}.")
    return quote(item.token, safe="")


def requests(
    item: HistoryItem, start: date, end: date, now: datetime | None = None, daily: bool = False
) -> list[str]:
    today = (now or datetime.now(IST)).astimezone(IST).date()
    key = key_of(item)
    out = []
    last_closed = min(end, today - timedelta(days=1))
    unit = "days" if daily else "minutes"
    if start <= last_closed:
        out.append(f"{URL}/{key}/{unit}/1/{last_closed.isoformat()}/{start.isoformat()}")
    if start <= today <= end and not daily:
        out.append(f"{URL}/intraday/{key}/minutes/1")
    return out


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
