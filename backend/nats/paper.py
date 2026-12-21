from __future__ import annotations

from typing import Any

from core.messaging.messaging import LEGS_PRICES

LEGS_WAIT = 0.5


async def leg_prices(app, keys: list[str]) -> dict[str, Any] | None:
    messaging = getattr(app.state, "messaging", None)
    if messaging is None or not keys:
        return None
    reply = await messaging.request(LEGS_PRICES, {"keys": keys}, wait=LEGS_WAIT)
    return reply if reply and reply.get("ok") else None
