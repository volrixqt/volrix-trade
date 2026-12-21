from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from core.messaging.messaging import LEGS_PRICES, OPEN_ORDERS, decode, encode
from core.security import signing

log = logging.getLogger("volrix.engine")


def nats_request(nc, timeout: float = 5.0):
    async def request(subject: str, payload: dict[str, Any]) -> dict[str, Any]:
        reply = await signing.request(nc, subject, encode(payload), wait=timeout)
        return decode(reply.data)

    return request


async def _open_orders(nc) -> dict[str, Any]:
    delay = 1.0
    while True:
        try:
            reply = await signing.request(nc, OPEN_ORDERS, b"{}", wait=30, what="list of open orders")
            data = decode(reply.data)
            if data.get("ok"):
                return data
            log.warning("Backend couldn't list open orders: %s", data.get("error"))
        except Exception as exc:
            log.info("Waiting for the backend to list open orders (%s)", type(exc).__name__)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 15)


TOUCH_TIMEOUT = 0.5


def live_touch(nc) -> Callable:
    async def touch(key: str, side: str) -> Decimal | None:
        reply = await signing.request(
            nc, LEGS_PRICES, encode({"keys": [key]}), wait=TOUCH_TIMEOUT, what="live price"
        )
        return touch_price(decode(reply.data), key, side)

    return touch


def touch_price(data: dict[str, Any], key: str, side: str) -> Decimal | None:
    quote = (data.get("quotes") or {}).get(key) or []
    last = (data.get("prices") or {}).get(key) or []
    best = quote[1 if side == "BUY" else 0] if len(quote) >= 2 else None
    found = [price for price in (best, last[0] if last else None) if price]
    if not found:
        return None
    try:
        values = [Decimal(str(price)) for price in found]
    except InvalidOperation:
        return None
    return max(values) if side == "BUY" else min(values)
