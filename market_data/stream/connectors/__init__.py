from .angelone import AngelOneConnector
from .arrow import ArrowConnector
from .base import (
    AccessUnavailable,
    AccountAccess,
    Connector,
    ConnectorHealth,
    ConnectorOptions,
    HubInput,
    Subscription,
    WebSocketConnector,
)
from .delta import DeltaConnector
from .fivepaisa import FivePaisaConnector
from .fyers import FyersConnector
from .kite import KiteConnector
from .kotak import KotakConnector
from .nubra import NubraConnector
from .pocketful import PocketfulConnector
from .upstox import UpstoxConnector

CONNECTORS = {
    KiteConnector.broker: KiteConnector,
    AngelOneConnector.broker: AngelOneConnector,
    FyersConnector.broker: FyersConnector,
    FivePaisaConnector.broker: FivePaisaConnector,
    DeltaConnector.broker: DeltaConnector,
    UpstoxConnector.broker: UpstoxConnector,
    KotakConnector.broker: KotakConnector,
    ArrowConnector.broker: ArrowConnector,
    PocketfulConnector.broker: PocketfulConnector,
    NubraConnector.broker: NubraConnector,
}

__all__ = [
    "CONNECTORS",
    "AccessUnavailable",
    "AccountAccess",
    "AngelOneConnector",
    "ArrowConnector",
    "Connector",
    "ConnectorHealth",
    "ConnectorOptions",
    "DeltaConnector",
    "FivePaisaConnector",
    "FyersConnector",
    "HubInput",
    "KiteConnector",
    "KotakConnector",
    "NubraConnector",
    "PocketfulConnector",
    "Subscription",
    "UpstoxConnector",
    "WebSocketConnector",
]
