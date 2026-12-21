from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

KEY = "market_data"

LIMITS = {
    "tick_days": (0, 90),
    "stale_seconds": (0, 3600),
    "stable_seconds": (5, 3600),
    "history_equity_days": (30, 1825),
    "history_option_days": (7, 365),
}
FLAGS = ("keep_candles", "open_interest", "greeks", "history", "history_split")
LISTS = ("history_accounts",)
MAX_ACCOUNTS = 50


@dataclass(frozen=True)
class MarketDataSettings:
    keep_candles: bool = False
    tick_days: int = 0
    open_interest: bool = True
    greeks: bool = True
    stale_seconds: int = 120
    stable_seconds: int = 60
    history: bool = True
    history_equity_days: int = 730
    history_option_days: int = 92
    history_accounts: tuple[int, ...] = ()
    history_split: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "history_accounts": list(self.history_accounts)}


DEFAULTS = MarketDataSettings()


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number == value or isinstance(value, str) else None


def _accounts(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, list | tuple) or len(value) > MAX_ACCOUNTS:
        return None
    ids = []
    for item in value:
        number = _int(item)
        if number is None or number < 1 or number in ids:
            return None
        ids.append(number)
    return tuple(ids)


def check(data: Mapping[str, Any], base: MarketDataSettings = DEFAULTS) -> tuple[MarketDataSettings, dict]:
    values = base.to_dict()
    errors: dict[str, str] = {}
    for name, value in data.items():
        if name in FLAGS:
            if isinstance(value, bool):
                values[name] = value
            else:
                errors[name] = "Use true or false."
        elif name in LIMITS:
            low, high = LIMITS[name]
            number = _int(value)
            if number is None or not low <= number <= high:
                errors[name] = f"Use a whole number from {low} to {high}."
            else:
                values[name] = number
        elif name in LISTS:
            ids = _accounts(value)
            if ids is None:
                errors[name] = f"Use a list of up to {MAX_ACCOUNTS} account ids, each once."
            else:
                values[name] = ids
        else:
            errors[name] = "Unknown setting."
    values["history_accounts"] = tuple(values["history_accounts"])
    return MarketDataSettings(**values), errors


def load(data: Mapping[str, Any] | None) -> MarketDataSettings:
    known = {k: v for k, v in (data or {}).items() if k in FLAGS or k in LIMITS or k in LISTS}
    settings, errors = check(known)
    if not errors:
        return settings
    return check({k: v for k, v in known.items() if k not in errors})[0]
