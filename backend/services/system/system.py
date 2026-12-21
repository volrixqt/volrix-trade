from __future__ import annotations

import asyncio
import logging
import os
import platform
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import Request

from core.system.files import Cached
from core.system.process import ProcessSampler, figure, load_psutil, report

from ...config.settings import settings
from .machine import Machine, git_version
from .services import Ask, Nats, Redis, Restarts, ask_services, monitor_url, service_row
from .storage import data_files

log = logging.getLogger("volrix.system")

FILES_EVERY = 30.0
HTTP_WAIT = 1.5


class Collector:
    def __init__(self, data_dir: Path, psutil: Any = None, monitor: str | None = None):
        self.psutil = psutil if psutil is not None else load_psutil()
        self.sampler = ProcessSampler(self.psutil)
        self.machine = Machine(self.psutil, data_dir)
        self.restarts = Restarts()
        self.redis = Redis()
        self.nats = Nats()
        self.files = Cached(FILES_EVERY, lambda: data_files(data_dir))
        self.monitor = monitor

    async def collect(self, ask: Ask, redis: Any, http: Any, nats_ok: bool = True) -> dict[str, Any]:
        results = await asyncio.gather(
            self.machine.sample(),
            report("backend", self.sampler),
            ask_services(ask, self.restarts),
            self.redis.read(redis, self.restarts),
            self.nats.read(http, self.monitor, self.restarts),
            self.files.get(),
            asyncio.to_thread(git_version),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                log.warning("System status part failed", exc_info=result)
        machine, backend, services, redis_part, nats_part, files, version = (
            None if isinstance(result, BaseException) else result for result in results
        )
        redis_row, redis_storage = redis_part or (None, None)
        nats_row, jetstream, nats_version = nats_part or (None, None, None)
        if backend is not None:
            backend["figures"] = [figure("state", "NATS connected" if nats_ok else "NATS disconnected")]
        rows = [service_row("backend", backend, self.restarts), *(services or [])]
        rows += [row for row in (nats_row, redis_row) if row is not None]
        problems = []
        if self.psutil is None:
            problems.append("psutil isn't installed in this image, so CPU and memory can't be measured.")
        return {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "machine": machine,
            "services": rows,
            "storage": {"files": files, "redis": redis_storage, "jetstream": jetstream},
            "versions": {
                **(version or {"commit": None, "branch": None}),
                "python": platform.python_version(),
                "nats": nats_version,
                "redis": (redis_storage or {}).get("version"),
            },
            "problems": problems,
        }


def collector(request: Request) -> Collector:
    current = getattr(request.app.state, "system", None)
    if current is None:
        current = Collector(settings.data_dir, monitor=monitor_url(os.environ.get("NATS_MONITOR_URL")))
        request.app.state.system = current
    return current


async def read_system(request: Request) -> dict[str, Any]:
    messaging = getattr(request.app.state, "messaging", None)

    async def ask(subject: str, payload: dict[str, Any], wait: float) -> dict[str, Any] | None:
        if messaging is None:
            return None
        return await messaging.request(subject, payload, wait=wait)

    async with httpx.AsyncClient(timeout=HTTP_WAIT, trust_env=False) as http:
        connected = messaging is not None and messaging.connected
        return await collector(request).collect(
            ask, getattr(request.app.state, "redis", None), http, connected
        )
