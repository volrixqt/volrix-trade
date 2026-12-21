from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

from core.scheduling.market_calendar import IST
from core.system.process import figure

from ..config.control import LAG_EVERY


def iso(moment: datetime | None) -> str | None:
    return moment.astimezone(IST).isoformat(timespec="seconds") if moment else None


class StatusMixin:
    def connections(self) -> list[dict[str, Any]]:
        active: dict[int, int] = {}
        routes = self.hub.routes
        for (account_id, key), connector in self.pool.placed.items():
            route = routes.get(key)
            if route is not None and route.active == account_id:
                found = id(connector)
                active[found] = active.get(found, 0) + 1
        now = time.monotonic()
        labels = (self.plan_summary or {}).get("accounts", {})
        out = []
        for connector in self.pool.connectors():
            health = connector.health()
            count = active.get(id(connector), 0)
            out.append(
                {
                    "name": health.name,
                    "account_id": health.account_id,
                    "label": labels.get(str(health.account_id), {}).get("label") or f"#{health.account_id}",
                    "broker": health.broker,
                    "index": health.index,
                    "state": health.state,
                    "instruments": health.instruments,
                    "capacity": health.capacity,
                    "active": count,
                    "standby": health.instruments - count,
                    "ticks": health.ticks,
                    "ticks_per_s": health.ticks_per_s,
                    "last_tick_age": round(now - health.last_tick_at, 1) if health.last_tick_at else None,
                    "connected_for": round(now - health.connected_since) if health.connected_since else None,
                    "reconnects": health.reconnects,
                    "queued": health.queued,
                    "waits": health.waits,
                    "oversize": health.oversize,
                    "error": health.error,
                }
            )
        return out

    async def figures(self) -> list[dict[str, Any]]:
        ticks = sum(connector.health().ticks_per_s for connector in self.pool.connectors())
        out = [
            figure("state", self.state),
            figure("instruments", len(self.hub.routes)),
            figure("ticks/s", round(ticks)),
        ]
        if self.tick_files is not None:
            out.append(figure("tick files", await self.tick_files.get(), "bytes"))
        return out

    def status(self) -> dict[str, Any]:
        now = datetime.now(IST)
        open_now, change = self.window(now)
        connections = self.connections()
        return {
            "ok": True,
            "at": now.isoformat(timespec="seconds"),
            "state": self.state,
            "running": self.running,
            "message": self.message,
            "mode": self.manual or "auto",
            "manual_until": iso(self.manual_until),
            "schedule": {"open": open_now, "next_change": iso(change), "segments": sorted(self.segments)},
            "started_at": iso(self.started_at),
            "plan": self.plan_summary,
            "settings": self.settings.to_dict(),
            "greeks_enabled": self.settings.greeks,
            "open_interest": self.settings.open_interest,
            "loaded": self.loaded,
            "connections": connections,
            "ticks_per_s": round(sum(c["ticks_per_s"] for c in connections), 1),
            "hub": self.hub.status(),
            "alerts": self.alerts.status(),
            "backfill": self.backfill.status(),
            "loop_lag": self.loop_lag(),
        }

    async def watch_loop(self) -> None:
        while True:
            started = time.perf_counter()
            await asyncio.sleep(LAG_EVERY)
            self.lags.append((time.perf_counter() - started - LAG_EVERY) * 1000)

    def loop_lag(self) -> dict[str, float] | None:
        if not self.lags:
            return None
        ordered = sorted(self.lags)
        count = len(ordered)
        return {
            "samples": count,
            "p50_ms": round(ordered[count // 2], 2),
            "p99_ms": round(ordered[int(count * 0.99)], 2),
            "max_ms": round(ordered[-1], 2),
        }
