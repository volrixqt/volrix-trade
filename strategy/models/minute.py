from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

from core.marketdata.codec import MinuteReady


@dataclass(slots=True)
class MinuteWork:
    event: MinuteReady
    sync: Future[dict[str, Any]] | None
    refresh: bool
    arrived: int | None = None
