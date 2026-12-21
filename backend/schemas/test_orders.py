import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, field_validator

MAX_PRICE = Decimal("2000")
SYMBOL = re.compile(r"[A-Z0-9&-]{1,30}")


def _clean_symbol(value: str) -> str:
    symbol = value.strip().upper()
    if not SYMBOL.fullmatch(symbol):
        raise ValueError("Enter an NSE symbol like IDEA or SBIN.")
    return symbol


class PreviewOut(BaseModel):
    symbol: str
    exchange: str
    last_price: Decimal | None
    suggested_price: Decimal | None
    market_open: bool
    after_market: bool
    market_note: str
    next_open: datetime | None
    max_price: Decimal


class TestOrderCreate(BaseModel):
    symbol: str
    price: str
    after_market: bool

    clean_symbol = field_validator("symbol")(_clean_symbol)

    @field_validator("price")
    @classmethod
    def check_price(cls, value: str) -> str:
        try:
            price = Decimal(value.strip())
        except InvalidOperation:
            raise ValueError("Enter a price like 8.55.") from None
        if not price.is_finite() or price <= 0:
            raise ValueError("Enter a price above zero.")
        if price != price.quantize(Decimal("0.01")):
            raise ValueError("Use at most two decimal places.")
        if price > MAX_PRICE:
            raise ValueError(f"Keep the test order under ₹{MAX_PRICE:,}; pick a lower-priced stock.")
        return str(price.quantize(Decimal("0.01")))


class TestOrderOut(BaseModel):
    id: int
    account_id: int
    broker_order_id: str
    exchange_order_id: str | None
    symbol: str
    exchange: str
    quantity: int
    price: str
    after_market: bool
    state: str
    broker_status: str | None
    message: str | None
    placed_at: datetime
    updated_at: datetime
