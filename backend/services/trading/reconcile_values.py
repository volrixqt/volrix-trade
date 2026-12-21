from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from brokers.shared.base import IST

MONEY_PLACES = {"INR": Decimal("0.01"), "USD": Decimal("0.0001")}


def number(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def text(value: Decimal | None, currency: str | None = None) -> str | None:
    if value is None:
        return None
    if currency is not None:
        value = value.quantize(MONEY_PLACES.get(currency, Decimal("0.01")))
    out = format(value.normalize(), "f")
    return "0" if out in ("-0", "") else out


def moment(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def instant(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def ist_day(value: Any) -> date | None:
    parsed = instant(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.date()
    return parsed.astimezone(IST).date()


def _signed(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


def _clock(value: datetime) -> str:
    return value.astimezone(IST).strftime("%H:%M:%S")
