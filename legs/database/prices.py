from __future__ import annotations

from datetime import datetime

from core.marketdata import store
from core.marketdata.ticks import rupees
from core.scheduling.market_calendar import IST


async def price_from_redis(redis, key: str) -> tuple[float, int] | None:
    latest = await store.latest(redis, key, datetime.now(IST).date())
    if latest is not None:
        return rupees(latest.close), latest.minute + 60_000
    return None
