from __future__ import annotations

import contextlib
from collections.abc import Iterable
from datetime import datetime

from core.marketdata.codec import decode_candles
from core.marketdata.store import bar_key
from core.scheduling.market_calendar import IST

READ_STRIKES = 20
READ_FUTURES = 2
DELTA_EXPIRIES = 3


def nearest(values: list[float], price: float | None) -> int:
    if price is None:
        return (len(values) - 1) // 2
    return min(range(len(values)), key=lambda n: (abs(values[n] - price), values[n]))


def around(rows: list, price: float | None) -> list:
    if not rows:
        return []
    center = nearest([float(strike) for strike, _ in rows], price)
    return rows[max(0, center - READ_STRIKES) : center + READ_STRIKES + 1]


class ReadsMixin:
    def read_keys(self) -> set[str]:
        keys: set[str] = set()
        for handler in self.data_handlers.values():
            keys |= self.handler_reads(handler)
        keys |= self.leg_reads()
        return {key for key in keys if isinstance(key, str) and key}

    def handler_reads(self, handler) -> set[str]:
        keys = set(getattr(handler, "_keys", None) or ())
        with contextlib.suppress(Exception):
            keys.add(handler.underlying_key)
        if getattr(handler, "kind", None) == "delta":
            with contextlib.suppress(Exception):
                keys |= self.delta_reads(handler)
            return keys
        with contextlib.suppress(Exception):
            for rank in range(READ_FUTURES):
                future = handler._ranked_future(handler._root, rank)
                if future is not None:
                    keys.add(future.key)
        with contextlib.suppress(Exception):
            keys |= self.option_reads(handler)
        return keys

    def option_reads(self, handler) -> set[str]:
        listed = getattr(handler, "_sortedExp", None)
        if not isinstance(listed, dict):
            return set()
        expiries = {e for name in ("weekly", "monthly") for e in listed.get(name) or () if e is not None}
        price = self.latest_close(handler.underlying_key)
        out: set[str] = set()
        for expiry in sorted(expiries):
            chain = handler._chain(expiry)
            if chain is None:
                continue
            rows = sorted(
                ((row.strike, row) for row in chain.rows if row.strike is not None), key=lambda pair: pair[0]
            )
            for _, row in around(rows, price):
                out.update(instrument.key for instrument in (row.ce, row.pe) if instrument is not None)
        return out

    def delta_reads(self, handler) -> set[str]:
        index = handler._index()
        out: set[str] = set()
        if index.perpetual is not None:
            out.add(index.perpetual.key)
        now = datetime.fromtimestamp(self.clock(), IST).replace(tzinfo=None)
        price = self.latest_close(handler.underlying_key)
        for expiry in sorted(e for e in index.by_expiry if e > now)[:DELTA_EXPIRIES]:
            by_strike: dict[float, list] = {}
            for strike, _, product in index.by_expiry[expiry]:
                by_strike.setdefault(strike, []).append(product)
            for _, products in around(sorted(by_strike.items()), price):
                out.update(product.key for product in products)
        return out

    def leg_reads(self) -> set[str]:
        legs = getattr(self.strategy, "__dict__", {}).get("_Legs") or {}
        out: set[str] = set()
        for leg in list(legs.values()):
            snapshot = getattr(leg, "_snapshot", None)
            if isinstance(snapshot, dict) and snapshot.get("instrument"):
                out.add(str(snapshot["instrument"]))
        return out

    def latest_close(self, key: str | None) -> float | None:
        if not key or self.redis is None or self.day is None:
            return None
        try:
            rows = self.redis.zrange(bar_key(self.day, key), -1, -1)
        except Exception:
            return None
        found = closes(rows)
        return found[-1] if found else None


def closes(rows: Iterable[bytes]) -> list[float]:
    out = []
    for row in rows or ():
        with contextlib.suppress(Exception):
            out.extend(candle.close / 100 for candle in decode_candles(row))
    return out

