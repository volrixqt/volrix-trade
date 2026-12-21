from __future__ import annotations

import os
from pathlib import Path

STORE_DIR = "history"
MEMORY_SHARE = 0.12
MEMORY_FLOOR = 512 * 1024**2
MEMORY_CAP = 4 * 1024**3
CGROUP_MEMORY = Path("/sys/fs/cgroup/memory.max")
DEFAULT_THREADS = 2
REOPEN_AFTER = 10.0
IDLE_CLOSE = 600.0
IDLE_CHECK = 60.0
RUN_HOLD = 6 * 3600.0
CATALOG_IDLE = 600.0
READS_AT_ONCE = 4
DEFAULT_MAX_PAYLOAD = 1024 * 1024
PARTS_KEEP = 60.0
PARTS_BYTES = 256 * 1024**2
INPUTS_TIMEOUT = 30.0
INPUTS_PATIENCE = 120.0
INPUTS_RETRY = 3.0


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "").strip() or "/data")


def store_dir() -> Path:
    return data_dir() / STORE_DIR


def machine_memory(cgroup: Path = CGROUP_MEMORY) -> int | None:
    found: list[int] = []
    try:
        found.append(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        pass
    try:
        text = cgroup.read_text().strip()
        if text != "max":
            found.append(int(text))
    except (OSError, ValueError):
        pass
    found = [n for n in found if n > 0]
    return min(found) if found else None


def memory_limit(total: int | None) -> str:
    if total is None:
        return f"{MEMORY_FLOOR * 2 // 1024**2}MB"
    share = int(total * MEMORY_SHARE)
    return f"{max(MEMORY_FLOOR, min(MEMORY_CAP, share)) // 1024**2}MB"


def memory_from_env() -> str:
    return os.environ.get("HISTORY_MEMORY_LIMIT", "").strip() or memory_limit(machine_memory())


def threads_from_env() -> int:
    try:
        return max(1, int(os.environ.get("HISTORY_THREADS", "").strip() or DEFAULT_THREADS))
    except ValueError:
        return DEFAULT_THREADS
