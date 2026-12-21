from __future__ import annotations

from datetime import date
from typing import Any

import httpx

from ..shared.base import (
    BrokerError,
    RateLimited,
    Session,
    SessionExpired,
    broker_reply,
    safe_message,
    transport_failure,
)
from ..shared.capabilities import INDEX_CODES
from ..shared.history import HistoryItem, Row, candle
from . import api

PATH = "market-data/1.0/historical/details"
SEGMENTS = frozenset({"nse_cm", "nse_fo", "bse_cm", "bse_fo"})


def neosymbol(item: HistoryItem) -> str:
    index = INDEX_CODES.get("kotak", {}).get(item.key)
    if index is not None:
        return f"{index[0]}|{index[2]}"
    segment = item.exchange.strip().lower()
    if segment not in SEGMENTS:
        raise BrokerError("Kotak Neo's history covers NSE and BSE only.")
    if not item.token:
        raise BrokerError(f"Kotak Neo has no token for {item.symbol or item.key}.")
    return f"{segment}|{item.token}"


def params(item: HistoryItem, start: date, end: date) -> dict[str, str]:
    return {
        "neosymbol": neosymbol(item),
        "fromdate": start.isoformat(),
        "todate": end.isoformat(),
        "interval": "1min",
    }


def parse(body: Any) -> list[Row]:
    data = body.get("data") if isinstance(body, dict) else None
    rows = data.get("candles") if isinstance(data, dict) else None
    out = []
    for raw in rows if isinstance(rows, list) else []:
        row = candle(raw)
        if row is not None:
            out.append(row)
    return out


async def get(
    client: httpx.AsyncClient, credentials: dict[str, str], session: Session, params: dict[str, str]
) -> Any:
    url = f"{api.session_base(session)}/{PATH}"
    try:
        response = await client.get(url, headers=api.quote_headers(credentials), params=params)
    except httpx.TransportError as exc:
        raise transport_failure("Kotak Neo", exc) from None
    answer = api.answer_of(response)
    body = answer.body
    fault = body.get("fault") if isinstance(body, dict) else None
    if isinstance(fault, dict) and not response.is_success:
        message = safe_message(fault.get("message"))
        reply = broker_reply("kotak", response, fault.get("code"), fault.get("message"))
        if response.status_code in (401, 403):
            raise SessionExpired(
                "Your Kotak Neo session has expired or was replaced. Log in again.", reply=reply
            )
        if response.status_code == 429:
            raise RateLimited("Kotak Neo is rate limiting history requests.", reply=reply)
        raise BrokerError(
            f"Kotak Neo refused the history request: {message}"
            if message
            else f"Kotak Neo refused the history request (HTTP {response.status_code}).",
            reply=reply,
        )
    body = api.check(answer)
    if isinstance(body, dict) and str(body.get("status", "")).lower() not in ("success", ""):
        raise BrokerError(
            f"Kotak Neo refused the history request: {safe_message(body.get('message')) or body.get('status')}",
            reply=answer.reply,
        )
    return body
