from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

MINIMUM = Decimal(1)
HIGH = Decimal(25)
PLACES = Decimal("0.01")
PERPETUALS = ("BTCUSD", "ETHUSD")
BROKER = "delta"
PERPETUAL = "perpetual_futures"


class LeverageInvalid(ValueError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def parse(value: Any) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise LeverageInvalid("Enter the leverage as a number, like 10.")
    try:
        number = Decimal(str(value).strip().lower().removesuffix("x"))
    except InvalidOperation:
        raise LeverageInvalid("Enter the leverage as a number, like 10.") from None
    if not number.is_finite():
        raise LeverageInvalid("Enter the leverage as a number, like 10.")
    if number < MINIMUM:
        raise LeverageInvalid(f"Use a leverage of at least {text(MINIMUM)}x.")
    if number != number.quantize(PLACES):
        raise LeverageInvalid("Use at most two decimals, like 12.5.")
    return Decimal(text(number))


def text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    number = value.normalize()
    return format(number.quantize(Decimal(1)) if number == number.to_integral_value() else number, "f")


def wanted(requested: Decimal | None, account: Decimal | None) -> Decimal | None:
    if requested is None:
        return account
    if account is None:
        return requested
    return min(requested, account)


def maximum(initial_margin: Any) -> Decimal | None:
    try:
        margin = Decimal(str(initial_margin))
    except (InvalidOperation, TypeError):
        return None
    if not margin.is_finite() or margin <= 0:
        return None
    return (Decimal(100) / margin).quantize(PLACES).normalize()


def applies(broker: str | None, series: str | None) -> bool:
    return broker == BROKER and series == PERPETUAL


def account_value(settings: dict[str, Any] | None, symbol: str | None) -> Decimal | None:
    values = (settings or {}).get("leverage")
    if not isinstance(values, dict) or not symbol:
        return None
    try:
        return parse(values.get(symbol))
    except LeverageInvalid:
        return None
