from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any

from ..shared.base import IST, BrokerError
from ..shared.history import HistoryItem, Row, last_moment, optional, whole

PATH = "charts/timeseries"
PRICES = ("open", "high", "low", "close")
VOLUME = "tick_volume"
OI = "cumulative_oi"
EXCHANGES = frozenset({"NSE", "BSE", "MCX"})
UNITS = frozenset({"MCX_FO"})


def kind(item: HistoryItem) -> str:
    if item.segment.endswith("_INDEX"):
        return "INDEX"
    if item.segment.endswith("_EQ"):
        return "STOCK"
    name = item.symbol.upper()
    return "OPT" if name.startswith("OPT_") or name.endswith(("CE", "PE")) else "FUT"


def name(item: HistoryItem) -> str:
    value = item.token if item.segment.endswith("_INDEX") else item.symbol
    if not value:
        raise BrokerError(f"Nubra has no name for {item.key}.")
    return value


def query(
    item: HistoryItem, start: date, end: date, oi: bool, until: datetime | None = None, daily: bool = False
) -> dict[str, Any]:
    exchange = item.exchange.strip().upper()
    if exchange not in EXCHANGES:
        raise BrokerError(f"Nubra history doesn't cover {item.exchange or item.segment}.")
    what = kind(item)
    fields = list(PRICES)
    if what != "INDEX":
        fields.append(VOLUME)
        if oi:
            fields.append(OI)
    first = datetime.combine(start, time(), IST).astimezone(UTC)
    last = last_moment(end, until).astimezone(UTC)
    return {
        "query": [
            {
                "exchange": exchange,
                "type": what,
                "values": [name(item)],
                "fields": fields,
                "startDate": first.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "endDate": last.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "interval": "1d" if daily else "1m",
                "intraDay": False,
                "realTime": False,
            }
        ]
    }


def _series(body: Any) -> dict[str, list]:
    for result in body.get("result") or [] if isinstance(body, dict) else []:
        for values in result.get("values") or []:
            if isinstance(values, dict):
                for fields in values.values():
                    if isinstance(fields, dict):
                        return fields
    return {}


def _points(series: dict[str, list], field: str) -> dict[int, Any]:
    out = {}
    for point in series.get(field) or []:
        if not isinstance(point, dict):
            continue
        stamp = point.get("ts", point.get("timestamp"))
        value = point.get("v", point.get("value"))
        if isinstance(stamp, (int, float)) and value is not None:
            out[int(stamp) // 1_000_000_000 * 1000] = value
    return out


def parse(body: Any, item: HistoryItem, oi: bool) -> list[Row]:
    series = _series(body)
    opens, highs, lows, closes = (_points(series, f) for f in PRICES)
    volumes = _points(series, VOLUME)
    interest = _points(series, OI) if oi else {}
    lot = max(item.lot_size, 1) if item.segment in UNITS else 1
    out = []
    for minute, close in closes.items():
        try:
            volume = whole(volumes.get(minute, 0)) if volumes else 0
            row = (
                minute,
                whole(opens[minute]),
                whole(highs[minute]),
                whole(lows[minute]),
                whole(close),
                round(volume / lot),
                None,
            )
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
        if oi and minute in interest:
            row = (*row[:6], optional(interest[minute]))
        out.append(row)
    return out
