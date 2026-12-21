from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from core.marketdata import store as live_store
from core.scheduling.market_calendar import IST

from ..database.store import HistoryStore
from .candles import live_days

log = logging.getLogger("volrix.history.read")

LIVE_ROWS = 2000
PRICE_PLACES = 6


def straddle_row(
    minute,
    strike,
    price,
    volume,
    oi,
    iv,
    open_=None,
    high=None,
    low=None,
    synthetic_open=None,
    synthetic_close=None,
) -> dict[str, Any]:
    def number(value, places=None):
        if value is None or value != value:
            return None
        return float(value) if places is None else round(float(value), places)

    close = number(price, PRICE_PLACES)
    row = {
        "minute": int(minute),
        "open": number(open_, PRICE_PLACES) if number(open_) is not None else close,
        "high": number(high, PRICE_PLACES) if number(high) is not None else close,
        "low": number(low, PRICE_PLACES) if number(low) is not None else close,
        "close": close,
        "volume": number(volume),
        "oi": number(oi),
        "strike": number(strike, PRICE_PLACES),
        "iv": number(iv),
        "live": False,
    }
    if number(synthetic_close) is not None:
        opening, closing = number(synthetic_open, PRICE_PLACES), number(synthetic_close, PRICE_PLACES)
        known = [v for v in (opening, closing) if v is not None]
        row["synthetic"] = {"open": opening, "high": max(known), "low": min(known), "close": closing}
    return row


def live_straddle(item: dict[str, Any]) -> dict[str, Any]:
    row = straddle_row(
        item["minute"],
        item.get("strike"),
        item.get("close"),
        item.get("volume"),
        item.get("oi"),
        item.get("iv"),
        item.get("open"),
        item.get("high"),
        item.get("low"),
    )
    if isinstance(item.get("synthetic"), dict):
        row["synthetic"] = item["synthetic"]
    return {**row, "live": True}


async def straddles_view(store: HistoryStore | None, redis, args: dict[str, Any]) -> dict[str, Any]:
    name, segment = str(args["underlying"]), str(args["segment"])
    wanted = date.fromisoformat(args["expiry"]) if args.get("expiry") else None
    low, high, limit = args.get("low"), args.get("high"), int(args["limit"])
    expiries: list[dict[str, Any]] = []
    if store is not None:
        expiries = await asyncio.to_thread(store.straddle_expiries, segment, name)
    today = datetime.now(IST).date()
    if wanted is None and expiries:
        later = [e for e in expiries if date.fromisoformat(e["expiry"]) >= today]
        wanted = date.fromisoformat((later[0] if later else expiries[-1])["expiry"])
    history: list[dict[str, Any]] = []
    if store is not None and wanted is not None:
        history = [
            straddle_row(*row)
            for row in await asyncio.to_thread(store.straddle_rows, segment, name, wanted, low, high, limit)
        ]
    live: list[dict[str, Any]] = []
    if redis is not None and wanted is not None and wanted >= today - timedelta(days=1):
        stored = next((e for e in expiries if e["expiry"] == wanted.isoformat()), None)
        through = live_store.candle_day(stored["last"]) if stored else None
        after = history[-1]["minute"] if history else (stored["last"] if stored else None)
        try:
            for day in [d for d in live_days(None) if through is None or d >= through]:
                for item in await live_store.straddles(
                    redis, segment, name, wanted, day, low, high, LIVE_ROWS
                ):
                    if after is not None and item["minute"] <= after:
                        continue
                    live.append(live_straddle(item))
        except Exception as exc:
            log.warning("Redis isn't reachable for straddles (%s)", type(exc).__name__)
    return {
        "underlying": name,
        "segment": segment,
        "expiry": wanted.isoformat() if wanted else None,
        "expiries": expiries,
        "candles": (history + live)[-limit:],
    }
