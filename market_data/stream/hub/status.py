from __future__ import annotations

from collections import defaultdict
from typing import Any

from core.marketdata.ticks import (
    EXCHANGES,
)

from ..candles.clock import MINUTE
from ..candles.rules import REASONS
from ..config.candles import CLOSE_GRACE_MS, EXCHANGE_FALLBACK_MS


class HubStatusMixin:
    def stages(self) -> dict[str, Any]:
        return {
            "input": self.source,
            "nats": self.distributor,
            "redis": self.redis,
            "ticks_file": self.archive,
        }

    def instruments(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        words = query.upper().split()
        now = self.mono()
        out = []
        for route in self.routes.values():
            item = route.item
            text = f"{item.symbol} {item.key}".upper()
            if words and not all(w in text for w in words):
                continue
            seen = route.seen.get(route.active)
            out.append(
                {
                    "key": item.key,
                    "symbol": item.symbol,
                    "primary": item.primary,
                    "backup": item.backup,
                    "hot": item.hot,
                    "active": route.active,
                    "active_label": self._label(route.active),
                    "on_backup": route.on_backup,
                    "moving": route.moving,
                    "reason": route.reason,
                    "last_tick_age": round(now - seen, 1) if seen else None,
                }
            )
            if len(out) >= limit:
                break
        return out

    def status(self) -> dict[str, Any]:
        active: dict[int, int] = defaultdict(int)
        on_backup = 0
        moving = 0
        for route in self.routes.values():
            account = route.active
            active[account] += 1
            if account != route.item.primary:
                on_backup += 1
            if route.moving is not None:
                moving += 1
        engine = self.engine
        stats = engine.builder.stats
        return {
            "instruments": len(self.routes),
            "unplaced": len(self.unplaced),
            "hot_unplaced": len(self.hot_unplaced),
            "unmovable": len(self.unmovable),
            "active_by_account": {str(k): v for k, v in sorted(active.items())},
            "on_backup": on_backup,
            "moving": moving,
            "counters": vars(self.counters).copy(),
            "candles": {
                "trades": stats.trades,
                "baselines": stats.baselines,
                "late": stats.late,
                "amended": stats.amended,
                "out_of_session": stats.out_of_session,
                "out_of_order": stats.out_of_order,
                "old_day": stats.old_day,
                "closed": stats.candles,
                "running": engine.builder.count_running(),
                "carried": stats.carried,
                "carry_behind": stats.carry_behind,
                "carry_reset": stats.carry_reset,
                "rebased": stats.rebased,
                "stale_volume": stats.stale_volume,
                "filled": stats.filled,
            },
            "closing": len(engine.jobs),
            "standby_ticks": sum(len(buffer) for buffer in self.standby.values()),
            "watermark": self.watermark or None,
            "exchanges": self._exchanges(),
            "feed_closes": {feed: dict(found) for feed, found in engine.feed_closes.items()},
            "queues": {name: stage.status() for name, stage in self.stages().items()},
            "behind": sorted(name for name, stage in self.stages().items() if stage.behind),
            "switches": list(self.switches)[:10],
            "backfills": list(self.backfills),
            "watch": self.watch_status(),
        }

    def _exchanges(self) -> dict[str, Any]:
        engine = self.engine
        out = {}
        for exchange in EXCHANGES:
            closes = engine.minute_closes[exchange]
            if not engine.exchange_segments[exchange] and not closes:
                continue
            closed = engine.builder.closed(exchange)
            out[exchange] = {
                "grace_ms": CLOSE_GRACE_MS[exchange],
                "fallback_ms": EXCHANGE_FALLBACK_MS[exchange],
                "clock_ms": engine.clock_ms[exchange],
                "closed_minute": closed - MINUTE if closed else None,
                "minute_closes": list(closes)[:15],
                "candles": dict(zip(REASONS, engine.close_totals[exchange], strict=True)),
            }
        return out
