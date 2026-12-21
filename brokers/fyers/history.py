from __future__ import annotations

from datetime import date
from typing import Any

from ..shared.base import BrokerError, RateLimited, safe_message
from ..shared.history import OutOfRange, Row, candle, optional

RATE_LIMITED = -360
INVALID_INPUT = -50


def params(symbol: str, start: date, end: date, oi: bool, daily: bool = False) -> dict[str, str]:
    values = {
        "symbol": symbol,
        "resolution": "1D" if daily else "1",
        "date_format": "1",
        "range_from": start.isoformat(),
        "range_to": end.isoformat(),
        "cont_flag": "0",
    }
    if oi:
        values["oi_flag"] = "1"
    return values


def parse(body: dict[str, Any], oi: bool) -> list[Row]:
    rows = body.get("candles")
    out = []
    for raw in rows if isinstance(rows, list) else []:
        row = candle(raw)
        if row is None:
            continue
        if oi and len(raw) > 6:
            row = (*row[:6], optional(raw[6]))
        out.append(row)
    return out


def failure(error: BrokerError) -> BrokerError | None:
    body = error.body if isinstance(error.body, dict) else {}
    if body.get("s") == "no_data":
        return None
    code = body.get("code")
    if code == RATE_LIMITED:
        return RateLimited(
            "FYERS is rate limiting requests. Wait a few seconds and try again.", reply=error.reply
        )
    details = body.get("data") if isinstance(body.get("data"), dict) else {}
    if code == INVALID_INPUT and "range_from" in details:
        return OutOfRange(
            safe_message(details["range_from"]) or "FYERS doesn't serve history that far back on this plan.",
            reply=error.reply,
        )
    if code == INVALID_INPUT and details:
        message = safe_message(next(iter(details.values())))
        if message:
            return BrokerError(message, body=body, reply=error.reply)
    return error
