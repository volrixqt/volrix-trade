from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ..shared.base import Answer, BrokerError, safe_message
from ..shared.capabilities import INDEX_CODES
from ..shared.history import HistoryItem, Row, candle

URL = "https://openapi.5paisa.com/V2/historical"
EXCHANGES = {"NSE": "N", "BSE": "B", "MCX": "M"}
SEGMENTS = {
    "NSE_EQ": ("N", "C"),
    "NSE_FO": ("N", "D"),
    "BSE_EQ": ("B", "C"),
    "BSE_FO": ("B", "D"),
    "MCX_FO": ("M", "D"),
    "NSE_INDEX": ("N", "C"),
    "BSE_INDEX": ("B", "C"),
}


def scrip(item: HistoryItem) -> tuple[str, str, str]:
    index = INDEX_CODES["fivepaisa"].get(item.key)
    if index is not None:
        return index[0], index[1], str(index[2])
    if item.segment not in SEGMENTS:
        raise BrokerError(f"5paisa history doesn't cover {item.segment}.")
    exchange, kind = SEGMENTS[item.segment]
    given = item.exchange.strip().upper()
    exchange = EXCHANGES.get(given, given[:1] or exchange)
    if not item.token:
        raise BrokerError(f"5paisa has no scrip code for {item.symbol or item.key}.")
    return exchange, kind, item.token


def url(item: HistoryItem, daily: bool = False) -> str:
    exchange, kind, code = scrip(item)
    return f"{URL}/{exchange}/{kind}/{code}/{'1d' if daily else '1m'}"


def params(start: date, end: date) -> dict[str, str]:
    return {"from": start.isoformat(), "end": (end + timedelta(days=1)).isoformat()}


def parse(body: dict[str, Any], answer: Answer | None = None) -> list[Row]:
    status = body.get("status")
    if status != "success":
        message = safe_message(status)
        raise BrokerError(
            f"5paisa refused the history request: {message}" if message else "5paisa returned no history.",
            body=body,
            reply=answer.reply if answer is not None else None,
        )
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    rows = data.get("candles")
    out = []
    for raw in rows if isinstance(rows, list) else []:
        row = candle(raw)
        if row is not None:
            out.append(row)
    return out
