from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

RECENT_LINES = 20


@dataclass
class Child:
    run: dict[str, Any]
    process: Any = None
    squareoff: Any = None
    state: str = "starting"
    started_at: str | None = None
    last_candle: str | None = None
    error: str | None = None
    stopping: bool = False
    crashes: list[float] = field(default_factory=list)
    restart_at: float | None = None
    lines: deque = field(default_factory=lambda: deque(maxlen=RECENT_LINES))
    memory_mb: float | None = None
    killed_for_memory: bool = False
    exit_code: int | None = None
    parked: bool = False
    resume_at: float | None = None

    @property
    def strategy_id(self) -> str:
        return str(self.run["strategy_id"])

    @property
    def run_id(self) -> str:
        return str(self.run["run_id"])

    @property
    def name(self) -> str:
        return str(self.run.get("name") or f"Strategy {self.strategy_id}")

    @property
    def pid(self) -> int | None:
        return None if self.process is None else self.process.pid

    def alive(self) -> bool:
        return self.process is not None and self.process.is_alive()

    def to_status(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "run_id": self.run_id,
            "state": self.state,
            "pid": self.pid if self.alive() else None,
            "started_at": self.started_at,
            "last_candle": self.last_candle,
            "error": self.error,
            "parked": self.parked,
        }
