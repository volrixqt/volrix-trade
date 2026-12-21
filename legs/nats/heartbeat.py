from __future__ import annotations

from ..config.nats import HEARTBEAT


def beat() -> None:
    HEARTBEAT.touch()
