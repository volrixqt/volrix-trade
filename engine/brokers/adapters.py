from __future__ import annotations

from typing import Any

from brokers.angelone.orders import AngelOneOrders
from brokers.arrow.orders import ArrowOrders
from brokers.delta.orders import DeltaOrders
from brokers.fivepaisa.orders import FivePaisaOrders
from brokers.fyers.orders import FyersOrders
from brokers.kite.orders import KiteOrders
from brokers.kotak.orders import KotakOrders
from brokers.network.route import Route
from brokers.nubra.orders import NubraOrders
from brokers.paper.orders import PaperOrders
from brokers.pocketful.orders import PocketfulOrders
from brokers.upstox.orders import UpstoxOrders
from core.telemetry.measure import measured

from ..nats.requests import nats_request

ADAPTERS = {
    "kite": KiteOrders,
    "fivepaisa": FivePaisaOrders,
    "fyers": FyersOrders,
    "angelone": AngelOneOrders,
    "pocketful": PocketfulOrders,
    "upstox": UpstoxOrders,
    "arrow": ArrowOrders,
    "nubra": NubraOrders,
    "kotak": KotakOrders,
    "delta": DeltaOrders,
}


def adapters(nc=None) -> dict[str, Any]:
    out: dict[str, Any] = {broker: measured(adapter(), broker) for broker, adapter in ADAPTERS.items()}
    out["paper"] = measured(PaperOrders(nats_request(nc) if nc is not None else None), "paper")
    return out


def routed_adapter(broker: str, route: Route) -> Any:
    adapter = ADAPTERS.get(broker)
    return measured(adapter(route=route), broker) if adapter is not None else None
