from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from core.messaging.messaging import CALENDAR_EXPIRIES
from core.scheduling.market_calendar import IST

REQUEST_TIMEOUT = 3.0
FAIL_PAUSE = 600.0
CACHE_SIZE = 16
LOOKBACK_DAYS = 120
MONTHLY = frozenset({"monthly", "long_dated"})
MONTHLY_ONLY_INDICES = frozenset({"BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "BANKEX"})
WEEKLY_RANKS = 3
MONTHLY_RANKS = 2
MCX_MONTHLY_RANKS = 3
STOCK_RANKS = 3
CALENDAR_MARKETS = {
    "NSE_FO": "NSE",
    "NSE_EQ": "NSE",
    "BSE_FO": "BSE",
    "BSE_EQ": "BSE",
    "MCX_FO": "MCX",
    "DELTA_FO": "DELTA",
}

log = logging.getLogger("volrix.strategy.data")


@dataclass(frozen=True)
class ListedExpiry:
    day: dt.date
    at: dt.datetime | None
    expiry_type: str
    contract_types: tuple[str, ...]
    status: str


def _listed(item: Any) -> ListedExpiry | None:
    if not isinstance(item, dict):
        return None
    try:
        day = dt.date.fromisoformat(str(item.get("date")))
    except ValueError:
        return None
    at = None
    if item.get("at"):
        try:
            moment = dt.datetime.fromisoformat(str(item["at"]).replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is not None and moment.tzinfo is not None:
            at = moment.astimezone(IST).replace(tzinfo=None)
    kinds = item.get("contract_types") if isinstance(item.get("contract_types"), list) else []
    return ListedExpiry(
        day,
        at,
        str(item.get("expiry_type") or "unknown"),
        tuple(str(kind).upper() for kind in kinds),
        str(item.get("status") or "confirmed"),
    )


def last_per_month(expiries: Iterable[dt.date]) -> list[dt.date]:
    latest: dict[tuple[int, int], dt.date] = {}
    for expiry in sorted(expiries):
        latest[(expiry.year, expiry.month)] = expiry
    return sorted(latest.values())


def parse(items: Any) -> list[ListedExpiry]:
    found = [entry for entry in map(_listed, items if isinstance(items, list) else []) if entry]
    return sorted(found, key=lambda e: (e.day, e.at or dt.datetime.min))


def previous_dates(
    listed: Iterable[ListedExpiry], day: dt.date, kind: str
) -> tuple[dt.date | None, dt.date | None]:
    past = [e for e in listed if e.day <= day and "OPTIONS" in e.contract_types and e.status != "cancelled"]
    if not past:
        return None, None
    latest = max(e.day for e in past)
    monthly = max((e.day for e in past if e.expiry_type in MONTHLY), default=None)
    if kind == "stock":
        return monthly, monthly
    if kind == "mcx":
        return latest, monthly or latest
    return latest, monthly


class CalendarExpiries:
    def __init__(
        self,
        transport: Any,
        timeout: float = REQUEST_TIMEOUT,
        pause: float = FAIL_PAUSE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.timeout = timeout
        self.pause = pause
        self.clock = clock
        self.failed_at: float | None = None
        self.requests = 0
        self._cache: dict[tuple, list[ListedExpiry]] = {}

    def _failed(self, reason: str) -> None:
        if self.failed_at is None:
            log.warning("The market calendar's expiries aren't available from the backend (%s)", reason)
        self.failed_at = self.clock()

    def listed(
        self, market: str, symbol: str, start: dt.date, end: dt.date, contract_type: str | None = "OPTIONS"
    ) -> list[ListedExpiry] | None:
        key = (market, symbol, start, end, contract_type)
        if key in self._cache:
            return self._cache[key]
        if self.failed_at is not None and self.clock() - self.failed_at < self.pause:
            return None
        payload = {
            "market": market,
            "symbol": symbol,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "contract_type": contract_type,
        }
        self.requests += 1
        try:
            reply = self.transport.request(CALENDAR_EXPIRIES, payload, self.timeout)
        except Exception as exc:
            self._failed(str(exc) or type(exc).__name__)
            return None
        if not isinstance(reply, dict) or not reply.get("ok"):
            self._failed(
                str((reply or {}).get("error") or "refused") if isinstance(reply, dict) else "refused"
            )
            return None
        self.failed_at = None
        found = parse(reply.get("expiries"))
        while len(self._cache) >= CACHE_SIZE:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = found
        return found
