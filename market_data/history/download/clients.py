from __future__ import annotations

from collections.abc import Callable
from typing import Any

from brokers import BROKERS
from brokers.delta.history import DeltaHistory
from brokers.network.route import Route
from brokers.shared.history import HISTORY
from brokers.shared.quotes import Pacer
from core.telemetry.measure import measured


def default_pacer(broker: str, account_id: int = 0) -> Pacer:
    return Pacer(HISTORY[broker].windows, headroom=1.0)


HISTORY_CLIENTS: dict[str, Callable[..., Any]] = {"delta": DeltaHistory}


def default_client(broker: str, route: Route | None = None) -> Any:
    return measured(HISTORY_CLIENTS.get(broker, BROKERS[broker])(route=route), broker)
