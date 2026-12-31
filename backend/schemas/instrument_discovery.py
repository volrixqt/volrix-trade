from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from core.catalog.instrument_catalog import Chain, ExpiryInfo, Underlying
from core.catalog.instruments import Instrument
from core.catalog.lots import lot_value

from .instruments import InstrumentOut

Number = int | float


def _num(value: Decimal | None) -> Number | None:
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


class DaysOut(BaseModel):
    current: date | None
    days: list[date]
    retention_days: int


class LimitChangeOut(BaseModel):
    expiry: date
    lot_size: int | None
    freeze_qty: int | None
    max_order_qty: int | None

    @classmethod
    def of(cls, info: ExpiryInfo) -> LimitChangeOut:
        return cls(
            expiry=info.expiry,
            lot_size=info.lot_size,
            freeze_qty=info.freeze_qty,
            max_order_qty=info.max_order_qty,
        )


class UnderlyingOut(BaseModel):
    name: str
    segment: str
    exchange: str
    types: list[str]
    lot_size: int | None
    lot_value: int | None
    nearest_expiry: date | None
    expiry_count: int
    key: str | None
    underlying_key: str | None
    freeze_qty: int | None
    max_order_qty: int | None
    limit_changes: list[LimitChangeOut]

    @classmethod
    def of(cls, item: Underlying) -> UnderlyingOut:
        return cls(
            name=item.name,
            segment=item.segment,
            exchange=item.exchange,
            types=list(item.types),
            lot_size=item.lot_size,
            lot_value=lot_value(item.segment, item.name, item.lot_size) if item.lot_size else None,
            nearest_expiry=item.nearest_expiry,
            expiry_count=item.expiry_count,
            key=item.key,
            underlying_key=item.underlying_key,
            freeze_qty=item.freeze_qty,
            max_order_qty=item.max_order_qty,
            limit_changes=[LimitChangeOut.of(info) for info in item.limit_changes()],
        )


class UnderlyingsOut(BaseModel):
    date: date
    total: int
    truncated: bool
    results: list[UnderlyingOut]


class ExpiryOut(BaseModel):
    expiry: date
    days_to_expiry: int
    monthly: bool
    options: bool
    futures: bool
    strike_count: int
    lot_size: int | None
    freeze_qty: int | None
    max_order_qty: int | None

    @classmethod
    def of(cls, info: ExpiryInfo) -> ExpiryOut:
        return cls(
            expiry=info.expiry,
            days_to_expiry=info.days_to_expiry,
            monthly=info.monthly,
            options=info.options,
            futures=info.futures,
            strike_count=info.strike_count,
            lot_size=info.lot_size,
            freeze_qty=info.freeze_qty,
            max_order_qty=info.max_order_qty,
        )


class ExpiriesOut(BaseModel):
    date: date
    underlying: str
    segment: str
    exchange: str
    type: Literal["OPT", "FUT"] | None
    expiries: list[ExpiryOut]


class LegBrokerOut(BaseModel):
    symbol: str
    token: str
    exchange: str


class LegOut(BaseModel):
    key: str
    token: int
    symbol: str
    display_name: str
    lot_size: int
    tick_size: Decimal | None
    freeze_qty: int | None
    max_order_qty: int | None
    brokers: dict[str, LegBrokerOut]

    @classmethod
    def of(cls, leg: Instrument | None) -> LegOut | None:
        if leg is None:
            return None
        return cls(
            key=leg.key,
            token=leg.token,
            symbol=leg.symbol,
            display_name=leg.display_name,
            lot_size=leg.lot_size,
            tick_size=leg.tick_size,
            freeze_qty=leg.freeze_qty,
            max_order_qty=leg.max_order_qty,
            brokers={
                b: LegBrokerOut(symbol=s.symbol, token=s.token, exchange=s.exchange)
                for b, s in leg.brokers.items()
            },
        )


class ChainRowOut(BaseModel):
    strike: Number
    ce: LegOut | None
    pe: LegOut | None


class StrikeStepOut(BaseModel):
    step: Number
    count: int


class ChainOut(BaseModel):
    date: date
    underlying: str
    segment: str
    exchange: str
    expiry: ExpiryOut
    brokers: list[str]
    lot_size: int | None
    tick_size: Decimal | None
    strike_step: Number | None
    strike_steps: list[StrikeStepOut]
    strikes: list[Number]
    future: LegOut | None
    rows: list[ChainRowOut]

    @classmethod
    def of(cls, chain: Chain) -> ChainOut:
        first = next((leg for row in chain.rows for leg in (row.ce, row.pe) if leg), None)
        return cls(
            date=chain.day,
            underlying=chain.underlying,
            segment=chain.segment,
            exchange=chain.exchange,
            expiry=ExpiryOut.of(chain.expiry),
            brokers=list(chain.brokers),
            lot_size=first.lot_size if first else None,
            tick_size=first.tick_size if first else None,
            strike_step=_num(chain.strike_step),
            strike_steps=[StrikeStepOut(step=_num(step), count=count) for step, count in chain.strike_steps],
            strikes=[_num(s) for s in chain.strikes],
            future=LegOut.of(chain.future),
            rows=[
                ChainRowOut(strike=_num(r.strike), ce=LegOut.of(r.ce), pe=LegOut.of(r.pe)) for r in chain.rows
            ],
        )


class FutureOut(InstrumentOut):
    days_to_expiry: int | None


class FuturesOut(BaseModel):
    date: date
    underlying: str
    segment: str
    futures: list[FutureOut]


class FoundOut(BaseModel):
    date: date
    instrument: InstrumentOut


class FormatExampleOut(BaseModel):
    key: str
    symbol: str
    display_name: str


class FormatOut(BaseModel):
    exchange: str
    kind: str
    pattern: str
    description: str
    examples: list[FormatExampleOut]
    total: int
    matched: int | None


class BrokerFormatsOut(BaseModel):
    broker: str
    name: str
    formats: list[FormatOut]


class FormatsOut(BaseModel):
    date: date
    brokers: list[BrokerFormatsOut]
