from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from core.messaging.messaging import SYSTEM_PROCESS, nats_url
from core.system.process import Rate, figure

SERVICES = ("stream", "history", "engine", "legs", "strategy", "scheduler")
ASK_WAIT = 1.5
STARTING_S = 60
NATS_MONITOR_PORT = 8222

Ask = Callable[[str, dict[str, Any], float], Awaitable[dict[str, Any] | None]]


class Restarts:
    def __init__(self) -> None:
        self.started: dict[str, str] = {}
        self.counts: dict[str, int] = {}

    def seen(self, name: str, started_at: str | None) -> int:
        if started_at:
            before = self.started.get(name)
            if before is not None and before != started_at:
                self.counts[name] = self.counts.get(name, 0) + 1
            self.started[name] = started_at
        return self.counts.get(name, 0)


def down(name: str, restarts: Restarts, note: str | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "state": "down",
        "started_at": None,
        "uptime_s": None,
        "cpu_percent": None,
        "rss_bytes": None,
        "threads": None,
        "processes": None,
        "restarts": restarts.seen(name, None),
        "measured": False,
        "python": None,
        "figures": [],
        "note": note,
    }


def service_row(name: str, reply: dict[str, Any] | None, restarts: Restarts) -> dict[str, Any]:
    if not reply or not reply.get("ok"):
        return down(name, restarts, "No answer" if not reply else str(reply.get("error") or "Failed"))
    process = reply.get("process") or {}
    uptime = process.get("uptime_s")
    return {
        "name": name,
        "state": "starting" if uptime is not None and uptime < STARTING_S else "up",
        "started_at": process.get("started_at"),
        "uptime_s": uptime,
        "cpu_percent": process.get("cpu_percent"),
        "rss_bytes": process.get("rss_bytes"),
        "threads": process.get("threads"),
        "processes": process.get("processes"),
        "restarts": restarts.seen(name, process.get("started_at")),
        "measured": bool(process),
        "python": reply.get("python"),
        "figures": list(reply.get("figures") or []),
        "note": None if process else "Process stats need psutil (rebuild the image)",
    }


async def ask_services(
    ask: Ask, restarts: Restarts, services: tuple[str, ...] = SERVICES, wait: float = ASK_WAIT
) -> list[dict[str, Any]]:
    async def one(name: str) -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(ask(SYSTEM_PROCESS.format(service=name), {}, wait), wait + 0.5)
        except Exception:
            return None

    replies = await asyncio.gather(*(one(name) for name in services))
    return [service_row(name, reply, restarts) for name, reply in zip(services, replies, strict=True)]


def _started(uptime_s: float | None, now: datetime) -> str | None:
    if uptime_s is None:
        return None
    return (now - timedelta(seconds=uptime_s)).isoformat(timespec="seconds")


def _rate(rate: Rate, total: float | None, clock: Callable[[], float]) -> float | None:
    return None if total is None else rate.update(clock(), total)


class Redis:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.cpu = Rate()
        self.clock = clock

    async def read(self, client: Any, restarts: Restarts, wait: float = ASK_WAIT) -> tuple[dict, dict | None]:
        if client is None:
            return down("redis", restarts, "Not configured"), None
        try:
            info = await asyncio.wait_for(client.info(), wait)
            keys = await asyncio.wait_for(client.dbsize(), wait)
        except Exception:
            return down("redis", restarts, "No answer"), None
        now = datetime.now(UTC)
        uptime = info.get("uptime_in_seconds")
        started = _started(uptime, now)
        cpu_seconds = [info.get(name) for name in ("used_cpu_sys", "used_cpu_user")]
        total = sum(float(value) for value in cpu_seconds) if None not in cpu_seconds else None
        rate = _rate(self.cpu, total, self.clock)
        row = {
            **down("redis", restarts),
            "state": "up",
            "started_at": started,
            "uptime_s": uptime,
            "cpu_percent": None if rate is None else round(rate * 100, 1),
            "rss_bytes": info.get("used_memory_rss"),
            "restarts": restarts.seen("redis", info.get("run_id")),
            "measured": True,
            "figures": [figure("keys", keys), figure("clients", info.get("connected_clients"))],
            "note": None,
        }
        storage = {
            "used_bytes": info.get("used_memory"),
            "peak_bytes": info.get("used_memory_peak"),
            "max_bytes": info.get("maxmemory") or None,
            "keys": keys,
            "version": info.get("redis_version"),
        }
        return row, storage


def monitor_url(env_url: str | None = None) -> str | None:
    if env_url:
        return env_url.rstrip("/")
    url = nats_url()
    host = urlparse(url).hostname if url else None
    return f"http://{host}:{NATS_MONITOR_PORT}" if host else None


def jetstream(jsz: dict[str, Any]) -> dict[str, Any]:
    streams = []
    for account in jsz.get("account_details") or []:
        for stream in account.get("stream_detail") or []:
            state = stream.get("state") or {}
            streams.append(
                {
                    "name": stream.get("name"),
                    "messages": state.get("messages", 0),
                    "bytes": state.get("bytes", 0),
                    "consumers": state.get("consumer_count", 0),
                }
            )
    streams.sort(key=lambda item: (-int(item["bytes"] or 0), str(item["name"])))
    return {
        "bytes": sum(int(item["bytes"] or 0) for item in streams),
        "messages": sum(int(item["messages"] or 0) for item in streams),
        "max_bytes": (jsz.get("config") or {}).get("max_storage"),
        "streams": streams,
    }


class Nats:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.messages = Rate()
        self.clock = clock

    async def read(
        self, http: Any, base: str | None, restarts: Restarts
    ) -> tuple[dict, dict | None, str | None]:
        if not base:
            return down("nats", restarts, "Not configured"), None, None
        try:
            varz_reply, jsz_reply = await asyncio.gather(
                http.get(f"{base}/varz"),
                http.get(f"{base}/jsz", params={"streams": "true", "config": "true"}),
            )
            varz = varz_reply.json()
            jsz = jsz_reply.json() if jsz_reply.status_code == 200 else {}
        except Exception:
            return down("nats", restarts, "Monitoring port not reachable"), None, None
        now = datetime.now(UTC)
        uptime = None
        try:
            started_at = datetime.fromisoformat(str(varz["start"]))
            uptime = round(max((now - started_at).total_seconds(), 0))
        except (KeyError, ValueError):
            started_at = None
        started = started_at.astimezone(UTC).isoformat(timespec="seconds") if started_at else None
        in_msgs = varz.get("in_msgs")
        rate = _rate(self.messages, float(in_msgs) if in_msgs is not None else None, self.clock)
        row = {
            **down("nats", restarts),
            "state": "up",
            "started_at": started,
            "uptime_s": uptime,
            "cpu_percent": varz.get("cpu"),
            "rss_bytes": varz.get("mem"),
            "restarts": restarts.seen("nats", started),
            "measured": True,
            "figures": [
                figure("connections", varz.get("connections")),
                figure("msgs/s in", None if rate is None else round(rate)),
            ],
            "note": None,
        }
        return row, jetstream(jsz) if jsz else None, varz.get("version")
