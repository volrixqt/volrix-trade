from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from core.marketdata.codec import ASK, BID, TICK, tick_key
from core.marketdata.ticks import Candle, Tick
from core.scheduling.market_calendar import IST

from ..config.manager import CLOSE_CARRY_MS, LEVELS_CLOSE_MS, NO_PRICE_MS, QUOTE_FRESH_MS
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import OPEN_STATES
from ..models.values import seconds
from . import risk

log = logging.getLogger("volrix.legs")


class PricesMixin:
    def last(self, key: str | None) -> float | None:
        if not key:
            return None
        found = self.prices.get(key)
        return found[0] if found else None

    def prices_for(self, keys: Iterable[str]) -> dict[str, list[float | int]]:
        found: dict[str, list[float | int]] = {}
        for key in keys:
            price = self.prices.get(key)
            if price is not None:
                found[key] = [price[0], price[1]]
        return found

    def quotes_for(self, keys: Iterable[str]) -> dict[str, list[float | int | None]]:
        found: dict[str, list[float | int | None]] = {}
        now = self.clock()
        for key in keys:
            quote = self.quotes.get(key)
            if quote is not None and now - quote[2] <= QUOTE_FRESH_MS:
                found[key] = [quote[0], quote[1], quote[2]]
        return found

    def touch(self, key: str, side: str) -> float | None:
        found = self.quotes.get(key)
        if found is None or self.clock() - found[2] > QUOTE_FRESH_MS:
            return None
        price = found[1] if side == "BUY" else found[0]
        return price if price is not None and price > 0 else None

    def limit_base(self, key: str, side: str, buffer: float, last: float | None) -> tuple[float | None, str]:
        if buffer < 0:
            own = self.touch(key, "SELL" if side == "BUY" else "BUY")
            base = risk.passive_base(side, own, last)
            label = "the best bid" if side == "BUY" else "the best ask"
        else:
            own = self.touch(key, side)
            base = risk.limit_base(side, own, last)
            label = "the best ask" if side == "BUY" else "the best bid"
        return base, ("the last price" if own is None or base != own else label)

    def seed_price(self, key: str, price: float, at_ms: int) -> None:
        if key not in self.prices:
            self.prices[key] = (price, at_ms)

    def seed_close(self, key: str, close: float, at_ms: int) -> None:
        found = self.closes.get(key)
        if found is None or found[1] <= at_ms:
            self.closes[key] = (close, at_ms)

    def closed(self, key: str | None) -> float | None:
        found = self.closes.get(key) if key else None
        if found is None:
            return None
        now = self.clock()
        if now - found[1] <= CLOSE_CARRY_MS or self._ist_day(found[1] - 60_000) == self._ist_day(now):
            return found[0]
        return None

    def recent_close(self, key: str | None) -> float | None:
        found = self.closes.get(key) if key else None
        if found is None or self.clock() - found[1] > LEVELS_CLOSE_MS:
            return None
        return found[0]

    def price_age(self, key: str) -> int | None:
        found = self.prices.get(key)
        if found is None:
            return None
        return self.clock() - max(found[1], self.tick_at.get(key, 0))

    def stale_while_open(self, key: str) -> int | None:
        age = self.price_age(key)
        if age is None or age <= NO_PRICE_MS:
            return None
        if not self._market_open(key.split(":")[0], self.clock(), {}):
            return None
        return age

    @staticmethod
    def _ist_day(ms: int):
        return datetime.fromtimestamp(ms / 1000, IST).date()

    def _close_fresh(self, key: str) -> bool:
        found = self.closes.get(key)
        return found is not None and found[1] >= self.clock() // 60_000 * 60_000

    def closes_wanted(self, request: dict[str, Any]) -> list[str]:
        op = request.get("op")
        if op == "add":
            items = [request.get("leg")]
        elif op == "add_many" and isinstance(request.get("legs"), list):
            items = request["legs"]
        elif op == "reenter":
            leg = self.legs.get(str(request.get("uid") or ""))
            items = [leg.request()] if leg is not None else []
        else:
            items = []
        found: dict[str, None] = {}
        for data in items:
            if not isinstance(data, dict):
                continue
            execution = data.get("execution")
            if isinstance(execution, dict) and execution.get("levels_from") == "fill":
                continue
            for key, _label in self._leg_keys(data):
                found.setdefault(key)
        return [key for key in found if not self._close_fresh(key)]

    def on_ticks(self, ticks: Iterable[Tick]) -> None:
        prices = self.prices
        quotes = self.quotes
        watch = self.tick_watch
        tick_at = self.tick_at
        count = 0
        recv = None
        for tick in ticks:
            count += 1
            price = tick.ltp / 100
            recv = tick.recv_ts
            prices[tick.key] = (price, recv)
            tick_at[tick.key] = recv
            if tick.bid is not None or tick.ask is not None:
                quotes[tick.key] = (
                    None if tick.bid is None else tick.bid / 100,
                    None if tick.ask is None else tick.ask / 100,
                    recv,
                )
            legs = watch.get(tick.key)
            if legs:
                for leg in list(legs.values()):
                    self._guarded(self._on_price, leg, price)
        self._ticked(count, recv)

    def on_tick_body(self, body: memoryview) -> None:
        prices = self.prices
        quotes = self.quotes
        watch = self.tick_watch
        tick_at = self.tick_at
        count = 0
        recv = None
        for flags, segment, _b, _a, token, _ts, _lt, recv, ltp, _q, _v, _p, _o, bid, ask, _bq, _aq in (
            TICK.iter_unpack(body)
        ):
            count += 1
            key = tick_key(segment, token)
            price = ltp / 100
            prices[key] = (price, recv)
            tick_at[key] = recv
            if flags & (BID | ASK):
                quotes[key] = (bid / 100 if flags & BID else None, ask / 100 if flags & ASK else None, recv)
            legs = watch.get(key)
            if legs:
                for leg in list(legs.values()):
                    self._guarded(self._on_price, leg, price)
        self._ticked(count, recv)

    def _ticked(self, count: int, recv: int | None) -> None:
        self.ticks += count
        if recv is not None:
            self.last_tick_ms = recv
        self._after()

    def _guarded(self, action: Callable[[Leg, float], None], leg: Leg, value: float) -> None:
        try:
            action(leg, value)
        except Exception:
            log.exception("Leg %s %s failed on a price update", leg.uid, leg.label)

    def on_bars(self, candles: Iterable[Candle]) -> None:
        for candle in candles:
            if not candle.final or candle.revised:
                continue
            self.bars += 1
            close = candle.close / 100
            if candle.key not in self.prices:
                self.prices[candle.key] = (close, candle.minute + 60_000)
            self.seed_close(candle.key, close, candle.minute + 60_000)
            legs = self.bar_watch.get(candle.key)
            if legs:
                for leg in list(legs.values()):
                    self._guarded(self._on_price, leg, close)
            spot = self.spot_watch.get(candle.key)
            if spot:
                for leg in list(spot.values()):
                    self._guarded(self._check_spot, leg, close)
        self._after()

    def _market_open(self, segment: str, now: int, cache: dict[str, bool]) -> bool:
        if segment not in cache:
            try:
                cache[segment] = self.calendar.is_open(segment, datetime.fromtimestamp(now / 1000, UTC))
            except Exception:
                log.exception("Couldn't tell whether %s is open", segment)
                cache[segment] = True
        return cache[segment]

    def _check_prices(self, now: int) -> None:
        cache: dict[str, bool] = {}
        for leg in list(self.legs.values()):
            if leg.no_price_since_ms is None and (leg.state not in OPEN_STATES or not leg.position):
                continue
            try:
                self._check_price(leg, now, cache)
            except Exception:
                log.exception("Leg %s %s price check failed", leg.uid, leg.label)

    def _check_price(self, leg: Leg, now: int, cache: dict[str, bool]) -> None:
        key = leg.instrument
        segment = key.split(":")[0]
        name = leg.symbol or key
        held = leg.state in OPEN_STATES and leg.position
        market = held and self._market_open(segment, now, cache)
        if held and not market:
            self.closed_at[segment] = now
        tick = self.tick_at.get(key, 0)
        if leg.no_price_since_ms is None:
            since = max(tick, self.closed_at.get(segment, 0), self.started_ms)
            if market and now - since >= NO_PRICE_MS:
                self._price_stale(leg, name, since, now)
            return
        since = leg.no_price_since_ms
        if held and market and tick <= since:
            return
        leg.no_price_since_ms = None
        if not held:
            return
        if tick > since:
            text = (
                f"Prices for {name} are back after {seconds(tick - since)}; the stop, target and trailing here "
                f"work again"
            )
        else:
            text = f"The market for {name} is closed, so no prices are expected until it opens"
        self._emit(leg, "note", text + ".")
        self._alert(
            leg,
            "info",
            f"price:{since}",
            f"{leg.strategy_name or 'Strategy'}: prices for {name} are back",
            f"{leg.label}: {text}.",
        )

    def _price_stale(self, leg: Leg, name: str, since: int, now: int) -> None:
        leg.no_price_since_ms = since
        stops = [a for a in leg.accounts if any(o.placed and not o.cancel for o in a.live_stops())]
        if stops:
            tail = f"broker stop orders still work ({', '.join(self._who(a) for a in stops)})"
        else:
            tail = "no broker stop order is resting for it"
        text = (
            f"No price for {name} for {seconds(now - since)}: the stop, target and trailing here are frozen; "
            f"{tail}"
        )
        self._emit(leg, "note", text + ".")
        self._alert(
            leg,
            "warning",
            f"noprice:{since}",
            f"{leg.strategy_name or 'Strategy'}: no price for {name}",
            f"{leg.label}: {text}. Check the data stream (Settings → Market data).",
        )

    def keys_for(self, request: dict[str, Any]) -> list[tuple[str, str]]:
        op = request.get("op")
        if op == "add" and isinstance(request.get("leg"), dict):
            return self._leg_keys(request["leg"])
        if op == "add_many" and isinstance(request.get("legs"), list):
            found: dict[str, str] = {}
            for data in request["legs"]:
                if isinstance(data, dict):
                    for key, label in self._leg_keys(data):
                        found.setdefault(key, label)
            return list(found.items())
        if op == "reenter":
            leg = self.legs.get(str(request.get("uid") or ""))
            if leg is not None:
                keys = [(leg.instrument, leg.symbol or leg.instrument)]
                if leg.underlying:
                    keys.append((leg.underlying, leg.underlying))
                return keys
        return []

    @staticmethod
    def _leg_keys(data: dict[str, Any]) -> list[tuple[str, str]]:
        keys = [(str(data.get("instrument") or ""), str(data.get("symbol") or data.get("instrument") or ""))]
        if data.get("underlying"):
            keys.append((str(data["underlying"]), str(data["underlying"])))
        return [(key, label) for key, label in keys if key]

    def _price_for(self, key: str, label: str) -> float:
        price = self.last(key)
        if price is None:
            raise LegError(f"No live price for {label}: it isn't in the data stream.")
        return price
