from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

ALL = "All segments"
EQUITY = "Equity"
COMMODITY = "Commodity"
INR = "INR"


@dataclass(frozen=True)
class FundsRow:
    segment: str
    available_margin: Decimal | None
    used_margin: Decimal | None = None
    cash: Decimal | None = None
    collateral: Decimal | None = None
    currency: str = INR


@dataclass(frozen=True)
class Funds:
    rows: tuple[FundsRow, ...]
    note: str | None = None


def amount(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).replace(",", "").strip()
    if not raw:
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def total(*values: Any) -> Decimal | None:
    numbers = [number for number in map(amount, values) if number is not None]
    return sum(numbers, Decimal(0)) if numbers else None


def first(row: dict[str, Any], *keys: str) -> Decimal | None:
    for key in keys:
        number = amount(row.get(key))
        if number is not None:
            return number
    return None


def dig(value: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def section(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def is_empty(row: FundsRow) -> bool:
    return not any((row.available_margin, row.used_margin, row.cash, row.collateral))
