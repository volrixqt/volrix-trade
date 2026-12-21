from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime

from core.marketdata import store
from core.marketdata.codec import (
    decode_candles,
)
from core.marketdata.ticks import (
    SEGMENT_EXCHANGE,
    split_key,
)

from ..candles.clock import MINUTE, ist_date, minute_of
from ..config.candles import TRADE_CANDLES
from ..config.hub import GAP_MS
from .routes import GAP_RECONNECT, Route

log = logging.getLogger("volrix.stream.hub")


class GapsMixin:
    async def resume_fills(self, redis) -> int:
        engine = self.engine
        builder = engine.builder
        keys = [
            key
            for key in self.routes
            if SEGMENT_EXCHANGE.get(split_key(key)[0]) in TRADE_CANDLES and builder.state(key).traded_day < 0
        ]
        if redis is None or not self.floor or not keys:
            return 0
        day = ist_date(self.floor)
        pipe = redis.pipeline(transaction=False)
        for key in keys:
            pipe.zrevrange(store.bar_key(day, key), 0, 0)
        found = await pipe.execute()
        if self.engine is not engine:
            return 0
        windows: dict[str, list[int]] = {}
        resumed = filled = 0
        for key, rows in zip(keys, found, strict=True):
            if self.engine is not engine:
                break
            candle = decode_candles(rows[0])[0] if rows else None
            if candle is None or candle.minute < self.floor or key not in self.routes:
                continue
            state = builder.state(key)
            before = (state.last, state.traded_day)
            through = engine.exchange_emitted[state.exchange]
            flats = builder.resume(key, candle, through, self.settings.open_interest)
            if flats is None:
                continue
            resumed += 1
            if not flats:
                continue
            until = flats[-1].minute + MINUTE
            try:
                await store.backfill(redis, key, flats, until, until, until)
            except Exception:
                last = state.last
                if self.engine is engine and last is flats[-1] and last.ticks == 0 and state.candle is None:
                    builder.unresume(key, *before)
                resumed -= 1
                log.warning("Couldn't write the no-trade minutes of %s after the start", key, exc_info=True)
                continue
            filled += len(flats)
            span = windows.setdefault(state.exchange, [flats[0].minute, until])
            span[0], span[1] = min(span[0], flats[0].minute), max(span[1], until)
        if windows:
            await store.add_greeks_redo(redis, day, [(e, lo, hi) for e, (lo, hi) in windows.items()])
        if resumed:
            log.info("Resumed the no-trade minutes of %d instrument(s) after the start, %d filled", resumed, filled)
        return filled

    def _watch_gap(
        self,
        route: Route,
        up: bool,
        health: dict[int, tuple],
        now_ms: int,
        reconnected: list[tuple[str, int]],
    ) -> None:
        if route.on_backup:
            connector = self.pool.connector_of(route.active, route.item.key)
            up = connector is not None and self._health(connector, health)[0]
        if not up:
            if not route.gap_since:
                route.gap_since = now_ms
            return
        if route.gap_since:
            if now_ms - route.gap_since >= GAP_MS:
                reconnected.append((route.item.key, minute_of(route.gap_since)))
            route.gap_since = 0

    def _reconnected(self, found: list[tuple[str, int]], now_ms: int) -> None:
        by_start: dict[int, list[str]] = defaultdict(list)
        for key, start in found:
            by_start[start].append(key)
        for start, keys in sorted(by_start.items()):
            self._gap(GAP_RECONNECT, keys, start, now_ms, minute_of(now_ms) + MINUTE)

    def _gap(self, reason: str, keys: list[str], start: int, now_ms: int, until: int | None = None) -> None:
        if not keys:
            return
        missing = set(self.unplaced)
        keys = [key for key in keys if key not in missing]
        if not keys:
            return
        until = until if until is not None else start + MINUTE
        summary = {
            "reason": reason,
            "at": datetime.fromtimestamp(now_ms / 1000, UTC).isoformat(timespec="seconds"),
            "keys": len(keys),
            "from": start,
            "to": until,
        }
        self.backfills.appendleft(summary)
        log.info("Backfill wanted (%s): %d instrument(s) up to %s", reason, len(keys), until)
        if self.gaps is None:
            return
        try:
            self.gaps({**summary, "keys": [[key, start, until] for key in keys]})
        except Exception:
            log.exception("Couldn't queue a backfill request")
