from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from fastapi import FastAPI

from core.messaging.messaging import LEGS_RPC
from core.scheduling.market_calendar import IST

from ..strategies.pnl import _number as number
from ..strategies.pnl import side_sign

CACHE_SECONDS = 1.0
ASK_TIMEOUT = 1.0

Starts = dict[str, dict[str, dict[str, Any]]]


def entered_before(account: dict[str, Any], today: str) -> bool:
    """Whether any of the account's entries filled before today, so part of its P&L can be from earlier days."""
    for order in account.get("orders") or []:
        if not isinstance(order, dict) or order.get("kind") != "entry" or not number(order.get("filled")):
            continue
        try:
            filled = datetime.fromisoformat(str(order.get("updated_at") or order.get("sent_at")))
        except ValueError:
            continue
        if filled.astimezone(IST).date().isoformat() < today:
            return True
    return False


async def day_starts(app: FastAPI, legs: list[dict[str, Any]], today: str) -> Starts:
    """What the leg handler counts today's P&L from, for legs held since an earlier day. It knows the previous
    closes, so the dashboard shows the same P&L that the account limits use. While it doesn't answer, the amounts
    it gave earlier the same day stay in use."""
    if not any(entered_before(account, today) for leg in legs for account in leg.get("accounts") or []):
        return {}
    at, day, found = getattr(app.state, "day_starts", None) or (0.0, "", {})
    now = time.monotonic()
    if day == today and now - at < CACHE_SECONDS:
        return found
    messaging = getattr(app.state, "messaging", None)
    reply = (
        None
        if messaging is None
        else await messaging.request(LEGS_RPC, {"op": "day_starts"}, wait=ASK_TIMEOUT)
    )
    if reply and reply.get("ok") and reply.get("day") == today:
        found = reply["legs"]
    elif day != today:
        found = {}
    app.state.day_starts = (time.monotonic(), today, found)
    return found


def today_amounts(
    leg: dict[str, Any],
    account: dict[str, Any],
    starts: Starts,
    today: str,
    held: float,
    open_value: float | None,
    booked: float,
) -> tuple[float | None, float]:
    """Splits the account's P&L from entry into today's open and booked part. Open is None while it isn't known."""
    if not entered_before(account, today):
        return open_value, booked
    item = (starts.get(str(leg.get("uid"))) or {}).get(str(account.get("account_id"))) or {}
    before, start = number(item.get("before")), number(item.get("start"))
    if before is None:
        return None, 0.0
    if held <= 0:
        return 0.0, booked - before
    entry = number(account.get("entry_avg"))
    if start is None or entry is None:
        return None, 0.0
    shift = side_sign(leg.get("side")) * (start - entry) * held * (number(leg.get("lot_size")) or 1.0)
    return None if open_value is None else open_value - shift, booked - before + shift
