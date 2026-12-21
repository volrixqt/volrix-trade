from __future__ import annotations

import asyncio
import os
import platform
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.system.process import SETTLE, Rate

BUSY_FIELDS = ("user", "nice", "system", "irq", "softirq", "steal")
CGROUP = Path("/sys/fs/cgroup")
REPO = Path(__file__).resolve().parents[3]


def where(release: str, in_container: bool) -> dict[str, str]:
    if not in_container:
        return {"kind": "machine", "label": "This machine"}
    if "linuxkit" in release or "microsoft" in release.lower():
        return {"kind": "docker-vm", "label": "Docker VM"}
    return {"kind": "host", "label": "Host"}


def cgroup_limits(root: Path = CGROUP) -> dict[str, float | None]:
    memory: float | None = None
    cpus: float | None = None
    try:
        text = (root / "memory.max").read_text().strip()
        memory = None if text == "max" else float(text)
    except (OSError, ValueError):
        pass
    try:
        quota, period = (root / "cpu.max").read_text().split()[:2]
        cpus = None if quota == "max" else round(float(quota) / float(period), 2)
    except (OSError, ValueError):
        pass
    return {"memory_bytes": memory, "cpus": cpus}


class Machine:
    def __init__(self, psutil: Any, data_dir: Path, clock: Callable[[], float] = time.monotonic):
        self.psutil = psutil
        self.data_dir = data_dir
        self.clock = clock
        self.cpu = Rate()
        self.place = where(platform.release(), Path("/.dockerenv").exists())

    def busy(self) -> float:
        times = self.psutil.cpu_times()
        return sum(getattr(times, name, 0.0) for name in BUSY_FIELDS)

    async def sample(self) -> dict[str, Any] | None:
        if self.psutil is None:
            return None
        busy = self.busy()
        if not self.cpu.ready(self.clock()):
            self.cpu.update(self.clock(), busy)
            await asyncio.sleep(SETTLE)
            busy = self.busy()
        rate = self.cpu.update(self.clock(), busy)
        cpus = self.psutil.cpu_count() or os.cpu_count() or 1
        memory = self.psutil.virtual_memory()
        try:
            disk = self.psutil.disk_usage(str(self.data_dir))
            disk_part = {
                "path": str(self.data_dir),
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
            }
        except OSError:
            disk_part = None
        try:
            load = [round(value, 2) for value in os.getloadavg()]
        except OSError:
            load = None
        return {
            **self.place,
            "kernel": platform.release(),
            "cpus": cpus,
            "cpu_percent": None if rate is None else round(min(rate / cpus * 100, 100.0), 1),
            "load": load,
            "memory": {"total": memory.total, "used": memory.used, "available": memory.available},
            "disk": disk_part,
            "uptime_s": round(max(time.time() - self.psutil.boot_time(), 0)),
            "limits": cgroup_limits(),
        }


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def git_version(root: Path = REPO, env: dict[str, str] | None = None) -> dict[str, str | None]:
    env = os.environ if env is None else env
    if env.get("GIT_COMMIT"):
        return {"commit": env["GIT_COMMIT"][:12], "branch": env.get("GIT_BRANCH") or None}
    gitdir = root / ".git"
    if gitdir.is_file():
        pointer = _read(gitdir) or ""
        if not pointer.startswith("gitdir:"):
            return {"commit": None, "branch": None}
        gitdir = (root / pointer.removeprefix("gitdir:").strip()).resolve()
    head = _read(gitdir / "HEAD")
    if not head:
        return {"commit": None, "branch": None}
    if not head.startswith("ref:"):
        return {"commit": head[:12], "branch": None}
    ref = head.removeprefix("ref:").strip()
    branch = ref.removeprefix("refs/heads/")
    common = gitdir
    pointer = _read(gitdir / "commondir")
    if pointer:
        common = (gitdir / pointer).resolve()
    for base in (gitdir, common):
        commit = _read(base / ref)
        if commit:
            return {"commit": commit[:12], "branch": branch}
    for line in (_read(common / "packed-refs") or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref:
            return {"commit": parts[0][:12], "branch": branch}
    return {"commit": None, "branch": branch}
