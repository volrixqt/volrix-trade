from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from core.messaging.messaging import CALENDAR_SNAPSHOT
from core.scheduling.market_calendar import DELTA_FO, MCX_FO, NSE_FO, SEGMENTS, Calendar
from strategy.nats.transport import RequestTimeout


def calendar_segment(data: Any, params: dict[str, Any]) -> str:
    if getattr(data, "kind", None) == "delta":
        return DELTA_FO
    for value in (getattr(data, "calendar_segment", None), params.get("segment")):
        if isinstance(value, str) and value in SEGMENTS:
            return value
    return MCX_FO if getattr(data, "kind", None) == "mcx" else NSE_FO


def fetch_calendar(
    transport: Any, attempts: int = 3, pause: float = 2.0, should_stop: Callable[[], bool] | None = None
) -> Calendar | None:
    for attempt in range(attempts):
        try:
            data = transport.request(CALENDAR_SNAPSHOT, {}, 10)
        except RequestTimeout:
            data = None
        if data and data.get("ok") and isinstance(data.get("calendar"), dict):
            try:
                return Calendar.from_snapshot(data["calendar"])
            except (KeyError, TypeError, ValueError):
                return None
        if attempt + 1 < attempts and not (should_stop and should_stop()):
            time.sleep(pause)
    return None
