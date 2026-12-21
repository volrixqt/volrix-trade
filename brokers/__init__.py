from .angelone import AngelOne
from .arrow import Arrow
from .delta import Delta
from .fivepaisa import FivePaisa
from .fyers import Fyers
from .kite import Kite
from .kotak import Kotak
from .nubra import Nubra
from .paper import Paper
from .pocketful import Pocketful
from .shared.base import BrokerError, BrokerSpec, OrderResult, Session, SessionExpired, TestOrderRequest
from .upstox import Upstox

BROKERS = {
    broker.spec.id: broker
    for broker in (Kite, FivePaisa, Fyers, AngelOne, Pocketful, Upstox, Arrow, Nubra, Kotak, Delta, Paper)
}

__all__ = [
    "AngelOne",
    "Arrow",
    "BROKERS",
    "BrokerError",
    "BrokerSpec",
    "Delta",
    "FivePaisa",
    "Fyers",
    "Kite",
    "Kotak",
    "Nubra",
    "OrderResult",
    "Paper",
    "Pocketful",
    "Session",
    "SessionExpired",
    "TestOrderRequest",
    "Upstox",
]
