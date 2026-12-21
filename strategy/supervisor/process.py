from __future__ import annotations

import multiprocessing
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from strategy.supervisor.sandbox import run_sandboxed

PRELOAD = "strategy.supervisor.preload"


def _field_mb(text: str, name: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(name):
            parts = line.split()
            try:
                return int(parts[1]) / 1024
            except (IndexError, ValueError):
                return None
    return None


def read_rss_mb(pid: int | None) -> float | None:
    if not pid:
        return None
    try:
        found = _field_mb(Path(f"/proc/{pid}/smaps_rollup").read_text(), "Pss:")
    except OSError:
        found = None
    if found is not None:
        return found
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    return _field_mb(text, "VmRSS:")


def lingering(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return bool(fields) and fields[0] not in ("Z", "X")


class TrackedProcess:
    def __init__(self, process: Any) -> None:
        self.process = process

    @property
    def pid(self) -> int | None:
        return self.process.pid

    @property
    def name(self) -> str:
        return self.process.name

    def start(self) -> None:
        self.process.start()

    def orphaned(self) -> bool:
        return not self.process.is_alive() and lingering(self.process.pid)

    def is_alive(self) -> bool:
        return self.process.is_alive() or lingering(self.process.pid)

    @property
    def exitcode(self) -> int | None:
        return None if self.is_alive() else self.process.exitcode

    def signal(self, signum: int) -> None:
        if self.pid:
            try:
                os.kill(self.pid, signum)
            except ProcessLookupError:
                pass

    def interrupt(self) -> None:
        self.signal(signal.SIGINT)

    def terminate(self) -> None:
        if self.orphaned():
            self.signal(signal.SIGTERM)
        else:
            self.process.terminate()

    def kill(self) -> None:
        if self.orphaned():
            self.signal(signal.SIGKILL)
        else:
            self.process.kill()

    def join(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        self.process.join(timeout)
        while self.orphaned() and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.05)


def strategy_context() -> Any:
    try:
        context = multiprocessing.get_context("forkserver")
    except ValueError:
        return multiprocessing.get_context("spawn")
    context.set_forkserver_preload([PRELOAD])
    return context


class SpawnFactory:
    def __init__(self, target: Callable = run_sandboxed, instruments: Any = None) -> None:
        self.context = strategy_context()
        self.target = target
        if instruments is None and target is run_sandboxed:
            from strategy.supervisor.instruments import InstrumentService

            instruments = InstrumentService(os.environ.get("DATA_DIR", "data"))
        self.instruments = instruments

    def event(self) -> Any:
        return self.context.Event()

    def process(self, run: dict[str, Any], squareoff: Any) -> Any:
        kwargs: dict[str, Any] = {}
        channel = None
        if self.instruments is not None:
            channel = self.instruments.open()
            kwargs["instruments"] = channel
        process = TrackedProcess(
            self.context.Process(
                target=self.target, args=(run, squareoff), kwargs=kwargs, name=f"strategy-{run['strategy_id']}"
            )
        )
        if channel is not None:
            self.instruments.watch(channel, process)
        return process


def interrupt(process: Any) -> None:
    method = getattr(process, "interrupt", None)
    if callable(method):
        method()
    elif process.pid:
        os.kill(process.pid, signal.SIGINT)
