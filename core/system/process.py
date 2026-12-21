from __future__ import annotations

import asyncio
import inspect
import logging
import platform
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from core.messaging.messaging import SYSTEM_PROCESS, encode
from core.security import signing
from core.telemetry import wire as telemetry

log = logging.getLogger("volrix.system")

SETTLE = 0.3
FRESH = 0.2
STALE = 120.0

Figures = Callable[[], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]]

UNSIGNED_LABEL = "unsigned messages"
UNSIGNED_TITLE = "Unsigned messages are accepted"
UNSIGNED_MESSAGE = (
    f"{signing.ALLOW_ENV} is set, so the Volrix services accept orders, jobs and requests that no service "
    "signed. It is only for the minutes of a rolling upgrade: remove it from service.env and run "
    "docker compose up -d (docs/security.md)."
)


def load_psutil() -> Any:
    try:
        import psutil
    except ImportError:
        return None
    return psutil


def figure(label: str, value: Any, unit: str | None = None) -> dict[str, Any]:
    return {"label": label, "value": value, "unit": unit}


def unsigned_figures() -> list[dict[str, Any]]:
    return [figure(UNSIGNED_LABEL, "accepted")] if signing.allow_unsigned() else []


def warn_unsigned(service: str) -> bool:
    if not signing.allow_unsigned():
        return False
    log.critical("%s: %s", service, UNSIGNED_MESSAGE)
    return True


class Rate:
    def __init__(self, stale: float = STALE, fresh: float = FRESH) -> None:
        self.stale = stale
        self.fresh = fresh
        self.last: tuple[float, float] | None = None
        self.value: float | None = None

    def ready(self, now: float) -> bool:
        return self.last is not None and now - self.last[0] <= self.stale

    def update(self, now: float, total: float) -> float | None:
        if not self.ready(now):
            self.last = (now, total)
            self.value = None
            return None
        then, before = self.last
        if now - then < self.fresh:
            return self.value
        self.last = (now, total)
        self.value = max(total - before, 0.0) / (now - then)
        return self.value


class ProcessSampler:
    def __init__(
        self, psutil: Any = None, pid: int | None = None, clock: Callable[[], float] = time.monotonic
    ):
        self.psutil = psutil if psutil is not None else load_psutil()
        self.process = self.psutil.Process(pid) if self.psutil is not None else None
        self.clock = clock
        self.cpu = Rate()

    def tree(self) -> list[Any]:
        try:
            children = self.process.children(recursive=True)
        except self.psutil.Error:
            children = []
        return [self.process, *children]

    def read(self, procs: list[Any]) -> tuple[float, int, int]:
        cpu, rss, threads = 0.0, 0, 0
        for proc in procs:
            try:
                with proc.oneshot():
                    times = proc.cpu_times()
                    cpu += times.user + times.system
                    rss += proc.memory_info().rss
                    threads += proc.num_threads()
            except self.psutil.Error:
                continue
        return cpu, rss, threads

    async def sample(self) -> dict[str, Any] | None:
        if self.process is None:
            return None
        procs = self.tree()
        cpu, rss, threads = self.read(procs)
        if not self.cpu.ready(self.clock()):
            self.cpu.update(self.clock(), cpu)
            await asyncio.sleep(SETTLE)
            procs = self.tree()
            cpu, rss, threads = self.read(procs)
        rate = self.cpu.update(self.clock(), cpu)
        started = self.process.create_time()
        return {
            "pid": self.process.pid,
            "started_at": datetime.fromtimestamp(started, UTC).isoformat(timespec="seconds"),
            "uptime_s": round(max(time.time() - started, 0)),
            "cpu_percent": None if rate is None else round(rate * 100, 1),
            "rss_bytes": rss,
            "threads": threads,
            "processes": len(procs),
        }


async def report(service: str, sampler: ProcessSampler, figures: Figures | None = None) -> dict[str, Any]:
    extra: Any = None
    if figures is not None:
        try:
            extra = figures()
            if inspect.isawaitable(extra):
                extra = await extra
        except Exception:
            log.warning("Couldn't read the %s figures", service, exc_info=True)
            extra = None
    return {
        "ok": True,
        "service": service,
        "python": platform.python_version(),
        "process": await sampler.sample(),
        "figures": [*(extra or []), *unsigned_figures()],
    }


async def answer(nc: Any, service: str, figures: Figures | None = None) -> ProcessSampler:
    sampler = ProcessSampler()

    async def on_request(message: Any) -> None:
        try:
            reply = await report(service, sampler, figures)
        except Exception as exc:
            log.warning("System status failed", exc_info=True)
            reply = {"ok": False, "service": service, "error": type(exc).__name__}
        try:
            await message.respond(encode(reply))
        except Exception:
            pass

    warn_unsigned(service)
    await nc.subscribe(SYSTEM_PROCESS.format(service=service), cb=on_request)
    await telemetry.serve(nc, service)
    return sampler
