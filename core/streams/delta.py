from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from ..catalog.delta_products import BROKER, EXCHANGE, DeltaProduct, DeltaProducts
from ..catalog.instruments import BrokerSymbol, Instrument

DELTA_CRYPTO = "delta_crypto"
INDEX_SEGMENT = "DELTA_INDEX"
UNDERLYINGS = ("BTC", "ETH")
INDEXES = {"BTC": (1, ".DEXBTUSD"), "ETH": (2, ".DEETHUSD")}
QUOTING = "USD"
OPTION_TYPES = ("CE", "PE")
FRIDAY = 4


def index_key(underlying: str) -> str:
    return f"{INDEX_SEGMENT}:{INDEXES[underlying][0]}"


def index_instrument(underlying: str) -> Instrument:
    token, symbol = INDEXES[underlying]
    return Instrument(
        key=index_key(underlying),
        segment=INDEX_SEGMENT,
        exchange=EXCHANGE,
        token=token,
        symbol=symbol,
        name=underlying,
        display_name=f"{underlying} index ({symbol})",
        instrument_type="INDEX",
        series=None,
        expiry=None,
        strike=None,
        tick_size=None,
        lot_size=1,
        freeze_qty=None,
        max_order_qty=None,
        tradable=False,
        brokers={BROKER: BrokerSymbol(symbol, str(token), EXCHANGE, 1, None, 1)},
    )


INDEX_INSTRUMENTS = {index_key(name): index_instrument(name) for name in UNDERLYINGS}


def in_scope(product: DeltaProduct, underlying: str) -> bool:
    return (
        product.underlying == underlying
        and product.quoting_asset in (None, QUOTING)
        and product.contract_type in ("perpetual_futures", "call_options", "put_options")
    )


def perpetual(products: DeltaProducts, underlying: str) -> DeltaProduct | None:
    found = [p for p in products.products.values() if in_scope(p, underlying) and p.perpetual]
    return min(found, key=lambda p: p.product_id) if found else None


def weekly(expiry: date) -> bool:
    return expiry.weekday() == FRIDAY


def monthly(expiry: date) -> bool:
    return weekly(expiry) and (expiry + timedelta(days=7)).month != expiry.month


def options(products: DeltaProducts, underlying: str, now: datetime) -> dict[datetime, list[DeltaProduct]]:
    out: dict[datetime, list[DeltaProduct]] = {}
    for product in products.products.values():
        if not in_scope(product, underlying) or product.instrument_type not in OPTION_TYPES:
            continue
        settles = product.settlement_time
        if settles is None or settles <= now:
            continue
        out.setdefault(settles, []).append(product)
    return dict(sorted(out.items()))


@dataclass(frozen=True)
class DeltaUnderlying:
    name: str
    nearest_expiry: date | None
    expiries: int
    perpetual: str | None


def underlyings(products: DeltaProducts | None, now: datetime) -> list[DeltaUnderlying]:
    out = []
    for name in UNDERLYINGS:
        if products is None:
            out.append(DeltaUnderlying(name, None, 0, None))
            continue
        chains = options(products, name, now)
        perp = perpetual(products, name)
        first = next(iter(chains.values()), [])
        out.append(
            DeltaUnderlying(
                name, first[0].expiry if first else None, len(chains), perp.symbol if perp else None
            )
        )
    return out


def prices_wanted(names: Iterable[str]) -> dict[str, str]:
    return {index_key(n): f"{n}USD" for n in names if n in INDEXES}


def price_of(ticker: dict) -> Decimal | None:
    for field in ("spot_price", "mark_price", "close"):
        raw = ticker.get(field)
        if raw in (None, ""):
            continue
        try:
            value = Decimal(str(raw))
        except ArithmeticError:
            continue
        if value.is_finite() and value > 0:
            return value
    return None
