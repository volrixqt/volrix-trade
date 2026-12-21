from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..shared.history import HistoryItem, Row, candle, last_moment, minute_ms, optional

CANDLES = "/rest/secure/angelbroking/historical/v1/getCandleData"
OPEN_INTEREST = "/rest/secure/angelbroking/historical/v1/getOIData"
VOLUME_IN_LOTS = {"NSE_FO", "BSE_FO"}
OI_IN_UNITS = {"MCX_FO"}


def payload(
    item: HistoryItem, start: date, end: date, until: datetime | None = None, daily: bool = False
) -> dict[str, str]:
    last = last_moment(end, until)
    return {
        "exchange": item.exchange,
        "symboltoken": item.token,
        "interval": "ONE_DAY" if daily else "ONE_MINUTE",
        "fromdate": f"{start.isoformat()} 00:00",
        "todate": last.strftime("%Y-%m-%d %H:%M"),
    }


def _lot(item: HistoryItem) -> int:
    return max(item.lot_size, 1)


def parse(data: Any, item: HistoryItem) -> list[Row]:
    factor = _lot(item) if item.segment in VOLUME_IN_LOTS else 1
    out = []
    for raw in data if isinstance(data, list) else []:
        row = candle(raw, volume_factor=factor)
        if row is not None:
            out.append(row)
    return out


def parse_oi(data: Any, item: HistoryItem) -> dict[int, int]:
    divisor = _lot(item) if item.segment in OI_IN_UNITS else 1
    out = {}
    for raw in data if isinstance(data, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            minute = minute_ms(raw.get("time"))
        except (ValueError, TypeError):
            continue
        value = optional(raw.get("oi"))
        if value is not None:
            out[minute] = round(value / divisor)
    return out


def with_oi(rows: list[Row], oi: dict[int, int]) -> list[Row]:
    return [(*row[:6], oi.get(row[0])) for row in rows]
