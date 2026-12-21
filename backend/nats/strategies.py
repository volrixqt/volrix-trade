from __future__ import annotations

import asyncio
import logging

from fastapi import Request

from core.messaging.messaging import ASSIGNMENT_CHANGED, STREAMS_UPDATED

from ..database.session import utcnow

log = logging.getLogger("volrix.strategies")

bound: dict = {}


def bind(messaging) -> None:
    bound["messaging"] = messaging


async def assignment_changed(strategy_id: int | str | None = None) -> None:
    messaging = bound.get("messaging")
    if messaging is None:
        return
    payload = {"at": utcnow().isoformat()}
    if strategy_id is not None:
        payload["strategy_id"] = str(strategy_id)
    try:
        await messaging.publish(ASSIGNMENT_CHANGED, payload)
    except Exception:
        log.warning("Couldn't tell the leg handler that strategy %s's accounts changed", strategy_id)


async def _ask(request: Request, subject: str, payload: dict, wait: float) -> dict | None:
    messaging = getattr(request.app.state, "messaging", None)
    if messaging is None:
        return None
    return await messaging.request(subject, payload, wait=wait)


async def _needs_changed(request: Request) -> None:
    try:
        await request.app.state.messaging.publish(
            STREAMS_UPDATED, {"at": utcnow().isoformat(), "strategies": True}
        )
    except Exception:
        log.warning("Couldn't announce the strategies' market data change")


async def drained(subscription, attempts: int = 40) -> None:
    for _ in range(attempts):
        try:
            info = await subscription.consumer_info()
        except Exception:
            return
        if not info.num_pending and not info.num_ack_pending:
            return
        await asyncio.sleep(0.5)
