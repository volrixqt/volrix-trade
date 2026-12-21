from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..shared.base import IST, Answer, BrokerError, broker_reply, safe_message
from ..shared.history import HistoryItem, Row, candle, last_moment
from .api import BROKER, read

PATH = "/api/v1/charts"
ONE_MINUTE = "1"
EXCHANGES = frozenset({"NSE", "BSE", "NFO", "BFO", "MCX"})
MCX_OPEN = "09:00"


def exchange(item: HistoryItem) -> str:
    if item.segment.endswith("_INDEX"):
        raise BrokerError("Pocketful's chart history has no index candles.")
    found = item.exchange.strip().upper()
    if found not in EXCHANGES:
        raise BrokerError(f"Pocketful history doesn't cover {item.exchange or item.segment}.")
    if not item.token:
        raise BrokerError(f"Pocketful has no token for {item.symbol or item.key}.")
    return found


def params(item: HistoryItem, start: date, end: date, until: datetime | None = None) -> dict[str, str]:
    return {
        "exchange": exchange(item),
        "token": item.token,
        "candletype": ONE_MINUTE,
        "from_date": f"{start.isoformat()}T00:00:00",
        "to_date": last_moment(end, until).strftime("%Y-%m-%dT%H:%M:%S"),
    }


def parse(body: Any, item: HistoryItem, answer: Answer | None = None) -> list[Row]:
    if not isinstance(body, dict) or str(body.get("status", "")).lower() != "success":
        found = body if isinstance(body, dict) else {}
        message = safe_message(found.get("message"))
        raise BrokerError(
            f"Pocketful refused the history request: {message}"
            if message
            else "Pocketful returned no history.",
            reply=answer.reply if answer is not None else broker_reply(BROKER, None, *read(found)),
        )
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    rows = data.get("candles")
    out = []
    mcx = item.segment == "MCX_FO"
    for raw in rows if isinstance(rows, list) else []:
        row = candle(raw)
        if row is None:
            continue
        if mcx and datetime.fromtimestamp(row[0] / 1000, IST).strftime("%H:%M") == MCX_OPEN:
            continue
        out.append(row)
    return out
