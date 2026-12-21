from __future__ import annotations

from datetime import date, datetime
from typing import Any

import httpx

from ..shared.base import (
    Answer,
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    SessionExpired,
    UnreadableAnswer,
    json_or_none,
    safe_message,
    transport_failure,
)
from ..shared.history import HistoryItem, Row, last_moment, minute_ms, optional, whole

URL = "https://historical-api.arrow.trade/candle"
EXCHANGES = {"NSE": "nse", "NFO": "nfo", "BSE": "bse", "BFO": "bfo", "MCXFO": "mcx", "MCX": "mcx"}
INDEX_EXCHANGES = {"NSE_INDEX": "nse", "BSE_INDEX": "bse"}
OI_EXCHANGES = frozenset({"nfo", "bfo", "mcx"})


def exchange(item: HistoryItem) -> str:
    if item.segment in INDEX_EXCHANGES:
        return INDEX_EXCHANGES[item.segment]
    found = EXCHANGES.get(item.exchange.strip().upper())
    if found is None:
        raise BrokerError(f"Arrow history doesn't cover {item.exchange or item.segment}.")
    return found


def url(item: HistoryItem, daily: bool = False) -> str:
    if not item.token:
        raise BrokerError(f"Arrow has no token for {item.symbol or item.key}.")
    return f"{URL}/{exchange(item)}/{item.token}/{'day' if daily else 'min'}"


def params(
    item: HistoryItem, start: date, end: date, oi: bool, until: datetime | None = None
) -> dict[str, str]:
    values = {
        "from": f"{start.isoformat()}T00:00:00",
        "to": last_moment(end, until).strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if oi and exchange(item) in OI_EXCHANGES:
        values["oi"] = "1"
    return values


def parse(body: Any, oi: bool) -> list[Row]:
    rows = body.get("data") if isinstance(body, dict) else body
    out = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, (list, tuple)) or len(raw) < 6:
            continue
        try:
            row = (
                minute_ms(raw[0]),
                whole(raw[1]),
                whole(raw[2]),
                whole(raw[3]),
                whole(raw[4]),
                whole(raw[5]),
                None,
            )
        except (ValueError, TypeError, ArithmeticError):
            continue
        if oi and len(raw) > 6:
            row = (*row[:6], optional(raw[6]))
        out.append(row)
    return out


def read(body: Any) -> tuple[object, object]:
    if not isinstance(body, dict):
        return None, None
    return body.get("errorCode"), body.get("errorMessage") or body.get("message")


async def get(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], params: dict[str, str]
) -> tuple[Any, Answer]:
    try:
        response = await client.get(url, headers=headers, params=params)
    except httpx.TransportError as exc:
        raise transport_failure("Arrow", exc) from None
    body = json_or_none(response)
    answer = Answer("arrow", response, body, read)
    if response.is_success and isinstance(body, list):
        return body, answer
    detail = body if isinstance(body, dict) else {}
    message = safe_message(detail.get("errorMessage") or detail.get("message"))
    code = response.status_code
    if code == 401:
        raise SessionExpired("Your Arrow session has expired. Log in again.", reply=answer.reply)
    if code == 429:
        raise RateLimited("Arrow is rate limiting history requests.", reply=answer.reply)
    if code >= 500:
        raise BrokerUnreachable(
            message or "Arrow's history service had a problem. Try again.", body=detail, reply=answer.reply
        )
    if response.is_success and body is None:
        raise UnreadableAnswer(
            message or "Arrow's history service had a problem. Try again.", body=detail, reply=answer.reply
        )
    if response.is_success:
        return body, answer
    raise BrokerError(
        f"Arrow refused the history request: {message}"
        if message
        else f"Arrow refused the history request (HTTP {code}).",
        body=detail,
        reply=answer.reply,
    )
