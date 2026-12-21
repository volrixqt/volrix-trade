from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core.system.files import folder_bytes

DATABASE = "volrix.db"
BACKUP_PREFIX = "volrix-before-"
MOUNTED_DIRS = ("instruments", "candles/1m", "greeks/1m", "delta", "history")


def ensure_mounted_dirs(data_dir: Path) -> None:
    for name in MOUNTED_DIRS:
        (Path(data_dir) / name).mkdir(parents=True, exist_ok=True)


def data_files(data_dir: Path) -> dict[str, Any]:
    sizes = {"sqlite": 0, "backups": 0, "history": 0, "instruments": 0, "other": 0}
    backups = 0
    try:
        entries = list(os.scandir(data_dir))
    except OSError:
        return {**{name: None for name in sizes}, "backup_count": 0, "path": str(data_dir)}
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                size = folder_bytes(entry.path)
            elif entry.is_file(follow_symlinks=False):
                size = entry.stat(follow_symlinks=False).st_size
            else:
                continue
        except OSError:
            continue
        name = entry.name
        if name.startswith(DATABASE):
            sizes["sqlite"] += size
        elif name.startswith(BACKUP_PREFIX) and name.endswith(".db"):
            sizes["backups"] += size
            backups += 1
        elif name in ("history", "instruments"):
            sizes[name] += size
        else:
            sizes["other"] += size
    return {**sizes, "backup_count": backups, "path": str(data_dir)}
