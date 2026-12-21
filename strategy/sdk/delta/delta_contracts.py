from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from strategy.sdk.base.support import IST, normalize_zero_lots

ALIASES = {"BTCUSD": "BTC", "ETHUSD": "ETH"}
UNDERLYINGS = frozenset({"BTC", "ETH"})
LOT_SIZE = {"BTC": 0.001, "ETH": 0.01}
PERPETUALS = frozenset({"BTC", "ETH", "BTCUSD", "ETHUSD"})
SEGMENT = "DELTA_FO"
EXP_FORMAT = "%Y%m%dT%H%M%S%f"
EXPIRY_TYPES = frozenset({"daily", "weekly", "monthly", "all", "special"})
EXPIRY_ORDER = ("daily", "weekly", "monthly", "all", "special")
DAILY_SETTLEMENT = dt.time(17, 30)
SIDES = frozenset({"CE", "PE", "ATM", "SYN"})


def asset_name(symbol):
    symbol = str(symbol).upper()
    if symbol.endswith("USD"):
        symbol = symbol[:-3]
    if symbol not in UNDERLYINGS:
        raise ValueError("Delta supports BTC/BTCUSD and ETH/ETHUSD")
    return symbol


def is_delta_underlying(symbol, segment=None):
    if str(segment or "").strip().upper() == SEGMENT:
        return True
    return str(symbol or "").strip().upper() in PERPETUALS


def ist_naive(value):
    if isinstance(value, dt.datetime) and value.tzinfo is not None:
        return value.astimezone(IST).replace(tzinfo=None)
    return value


def expiry_key(expiry):
    if not isinstance(expiry, dt.datetime):
        raise ValueError("Delta expiry requires a datetime including its settlement time")
    return ist_naive(expiry).strftime(EXP_FORMAT)


def strike_text(strike):
    try:
        number = Decimal(str(strike))
    except InvalidOperation as exc:
        raise ValueError("Invalid Delta strike") from exc
    if not number.is_finite() or number <= 0 or number * 100 != (number * 100).to_integral_value():
        raise ValueError("Strike must be positive with at most two decimals")
    return format(number.normalize(), "f")


def option_symbol(asset, expiry, strike, side):
    if side not in SIDES:
        raise ValueError("Unknown Delta contract type")
    prefix = f"{asset_name(asset)}_{expiry_key(expiry)}"
    if side in {"ATM", "SYN"}:
        return f"{prefix}_{side}"
    return f"{prefix}_{strike_text(strike)}_{side}"


@lru_cache(maxsize=32768)
def parse_symbol(symbol):
    if symbol in PERPETUALS:
        return asset_name(symbol), None, None, "PERP"
    parts = str(symbol).split("_")
    if len(parts) not in {3, 4}:
        raise ValueError(f"Invalid Delta symbol: {symbol}")
    asset = asset_name(parts[0])
    try:
        expiry = dt.datetime.strptime(parts[1], EXP_FORMAT)
    except ValueError as exc:
        raise ValueError(f"Invalid Delta symbol: {symbol}") from exc
    side = parts[-1]
    if (len(parts) == 3 and side not in {"ATM", "SYN"}) or (len(parts) == 4 and side not in {"CE", "PE"}):
        raise ValueError(f"Invalid Delta symbol: {symbol}")
    strike = None
    if len(parts) == 4:
        strike_text(parts[2])
        strike = float(parts[2])
    return asset, expiry, strike, side


def try_parse(symbol):
    try:
        return parse_symbol(str(symbol))
    except (ValueError, TypeError):
        return None


def resolve_quantity(asset, qty=None, lots=None, size=None):
    size = Decimal(str(size if size else LOT_SIZE[asset_name(asset)]))
    try:
        if isinstance(qty, bool) or isinstance(lots, bool):
            raise ValueError("Boolean quantities are invalid")
        qty, lots = normalize_zero_lots(qty, lots)
        if lots is not None:
            count = Decimal(str(lots))
        elif qty is not None:
            count = Decimal(str(qty)) / size
        else:
            count = Decimal(1)
        if not count.is_finite() or count <= 0 or count != count.to_integral_value():
            raise ValueError("Delta lots must be a positive integer; qty must be a whole contract multiple")
        units = count * size
        if qty is not None and Decimal(str(qty)) != units:
            raise ValueError("qty and lots describe different Delta quantities")
        return float(units), int(count)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("Invalid Delta quantity") from exc


def units(lots, size):
    return float(Decimal(str(lots)) * Decimal(str(size)))


@lru_cache(maxsize=32768)
def display_symbol(symbol):
    asset, expiry, strike, side = parse_symbol(symbol)
    if side == "PERP":
        return f"{asset}USD Perpetual"
    precision = "microseconds" if expiry.microsecond else "seconds" if expiry.second else "minutes"
    label = f"{asset} {expiry:%d %b %Y} {expiry.time().isoformat(timespec=precision)} IST"
    if strike is not None:
        strike_label = f"{strike:,.2f}".rstrip("0").rstrip(".")
        return f"{label} | {strike_label} {side}"
    return f"{label} | {side}"


def daily_cycle_expiry(timestamp, offset=0):
    settlement = dt.datetime.combine(timestamp.date(), DAILY_SETTLEMENT)
    return settlement + dt.timedelta(days=offset + (timestamp >= settlement))


def matches(expiry, kind):
    if kind not in EXPIRY_TYPES:
        raise ValueError(f"Delta expType must be one of {sorted(EXPIRY_TYPES)}")
    if kind == "all":
        return True
    standard = expiry.time() == DAILY_SETTLEMENT
    if kind == "special":
        return not standard
    if not standard:
        return False
    if kind == "daily":
        return True
    if kind == "weekly":
        return expiry.weekday() == 4
    return expiry.weekday() == 4 and (expiry + dt.timedelta(days=7)).month != expiry.month


def select_expiries(listings, timestamp, kind, observed_until=None):
    observed_until = timestamp if observed_until is None else observed_until
    return sorted(
        expiry
        for expiry, first_seen in listings.items()
        if first_seen <= observed_until and timestamp < expiry and matches(expiry, kind)
    )


def expiry_exit_candle(expiry):
    return expiry.replace(second=0, microsecond=0) - dt.timedelta(minutes=2)


def previous_standard_expiry(timestamp, kind):
    settlement = dt.datetime.combine(timestamp.date(), DAILY_SETTLEMENT)
    if settlement > timestamp:
        settlement -= dt.timedelta(days=1)
    for _ in range(400):
        if matches(settlement, kind):
            return settlement
        settlement -= dt.timedelta(days=1)
    return None


__all__ = [
    "ALIASES",
    "DAILY_SETTLEMENT",
    "EXPIRY_TYPES",
    "LOT_SIZE",
    "asset_name",
    "daily_cycle_expiry",
    "display_symbol",
    "expiry_exit_candle",
    "expiry_key",
    "ist_naive",
    "matches",
    "option_symbol",
    "parse_symbol",
    "resolve_quantity",
    "select_expiries",
]
