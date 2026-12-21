from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def folder_bytes(path: Path | str) -> int:
    total = 0
    stack = [os.fspath(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def files_bytes(*paths: Path | str) -> int:
    total = 0
    for path in paths:
        try:
            total += os.path.getsize(path)
        except OSError:
            continue
    return total


class Cached:
    def __init__(self, every: float, read: Callable[[], Any], clock: Callable[[], float] = time.monotonic):
        self.every = every
        self.read = read
        self.clock = clock
        self.at: float | None = None
        self.value: Any = None
        self.lock = asyncio.Lock()

    async def get(self) -> Any:
        async with self.lock:
            if self.at is None or self.clock() - self.at > self.every:
                self.value = await asyncio.to_thread(self.read)
                self.at = self.clock()
            return self.value
