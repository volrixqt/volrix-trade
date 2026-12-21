from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from .errors import LegError
from .states import USD_SEGMENTS

SPEC_LIMIT = 2000
SYMBOL_LIMIT = 120


def iso_ms(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ms_of(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def decimal_text(value: Any) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)).normalize(), "f")


def money(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def whole(value: Any, label: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise LegError(f"{label} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        raise LegError(f"{label} must be a whole number.") from None
    if number < minimum:
        raise LegError(f"{label} must be at least {minimum}.")
    return number


def lot_number(value: Any) -> int | float:
    number = as_float(value)
    if number is None or number <= 0 or number != number:
        return 1
    return int(number) if number.is_integer() else number


def usd_key(key: str | None) -> bool:
    return bool(key) and str(key).split(":")[0] in USD_SEGMENTS


def seconds(ms: int | float) -> str:
    return f"{ms / 1000:g} s"


def plural(count: int, unit: str) -> str:
    return f"{count} {unit[:-1] if count == 1 and unit.endswith('s') else unit}"


def spec_value(value: Any) -> Any:
    if isinstance(value, (dict, list, str, int, float)) and not isinstance(value, bool):
        return copy.deepcopy(value) if len(json.dumps(value, default=str)) <= SPEC_LIMIT else None
    return None


def symbol_value(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    text = str(value).strip()
    return text[:SYMBOL_LIMIT] or None
