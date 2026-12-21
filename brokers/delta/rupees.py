import os
from decimal import ROUND_HALF_UP, Decimal

USD_INR_DEFAULT = Decimal(80)
PAISE = Decimal("0.01")


def usd_inr() -> Decimal:
    raw = os.environ.get("DELTA_USD_INR", "").strip()
    try:
        rate = Decimal(raw) if raw else USD_INR_DEFAULT
    except ArithmeticError:
        return USD_INR_DEFAULT
    return rate if rate.is_finite() and rate > 0 else USD_INR_DEFAULT


def in_rupees(value: Decimal | None, rate: Decimal) -> Decimal | None:
    return None if value is None else (value * rate).quantize(PAISE, rounding=ROUND_HALF_UP)
