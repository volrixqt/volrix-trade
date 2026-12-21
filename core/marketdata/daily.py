from __future__ import annotations

import json
import zlib
from datetime import date
from typing import Any

INDICES = frozenset({"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "BANKEX"})
START = date(2023, 1, 1)
INDEX_SEGMENTS = ("NSE_INDEX", "BSE_INDEX")
STOCK_SEGMENT = "NSE_EQ"
CSV_COLUMNS = ("key", "day", "open", "high", "low", "close", "volume")
MAX_ROWS = 10_000
SEGMENTS = (*INDEX_SEGMENTS, STOCK_SEGMENT)


def parse_day(value: Any, name: str) -> date | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise ValueError(f"{name}: use a date like 2026-11-19.") from None


def segments_of(segment: str | None) -> tuple[str, ...]:
    if segment is None or not segment.strip():
        return ()
    segment = segment.strip().upper()
    if segment not in SEGMENTS:
        raise ValueError(f"segment: use one of {', '.join(SEGMENTS)}.")
    return (segment,)


def daily_request(
    end: date, *, key: str | None = None, underlying: str | None = None, segment: str | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"end": end.isoformat()}
    if key:
        payload["key"] = key
    if underlying:
        payload["underlying"] = underlying
    if segment:
        payload["segment"] = segment
    return payload


def encode_daily(body: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(body, separators=(",", ":")).encode(), 6)


def decode_daily(data: bytes) -> dict[str, Any]:
    return json.loads(zlib.decompress(data))
