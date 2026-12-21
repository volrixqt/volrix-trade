from __future__ import annotations

from decimal import Decimal

from .orders import round_to_tick

OPTION_TYPES = ("CE", "PE")
MARKET_OPTIONS = Decimal("5")
MARKET_OTHERS = Decimal("1")
STOP_OPTIONS = Decimal("10")
STOP_OTHERS = Decimal("1")
CHASE_EVERY = 1.0
CHASE_ROUNDS = 10
FREE_PREFIX = "DELTA"
DEFAULT_TICK = Decimal("0.05")


def required(segment: str | None) -> bool:
    return bool(segment) and not str(segment).upper().startswith(FREE_PREFIX)


def is_option(instrument_type: str | None) -> bool:
    return str(instrument_type or "").upper() in OPTION_TYPES


def market_percent(instrument_type: str | None) -> Decimal:
    return MARKET_OPTIONS if is_option(instrument_type) else MARKET_OTHERS


def stop_percent(instrument_type: str | None) -> Decimal:
    return STOP_OPTIONS if is_option(instrument_type) else STOP_OTHERS


def band_price(side: str, reference: Decimal, percent: Decimal, tick: Decimal | None) -> Decimal:
    buy = side == "BUY"
    pad = reference * percent / 100
    value = round_to_tick(reference + pad if buy else reference - pad, tick, up=buy)
    step = tick if tick and tick > 0 else DEFAULT_TICK
    return value if value > 0 else step


def percent_text(percent: Decimal | None) -> str | None:
    if percent is None:
        return None
    return format(percent.normalize(), "f")
