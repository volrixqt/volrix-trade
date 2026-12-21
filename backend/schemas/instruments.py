from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from core.catalog.instruments import INSTRUMENT_COLUMNS, Instrument


class BrokerSymbolOut(BaseModel):
    symbol: str
    token: str
    exchange: str
    lot_size: int | None
    freeze_qty: int | None
    qty_multiplier: int | None


class InstrumentOut(BaseModel):
    key: str
    segment: str
    exchange: str
    token: int
    symbol: str
    name: str
    display_name: str
    instrument_type: str
    series: str | None
    expiry: date | None
    strike: Decimal | None
    tick_size: Decimal | None
    lot_size: int
    freeze_qty: int | None
    max_order_qty: int | None
    tradable: bool
    brokers: dict[str, BrokerSymbolOut | None]
    contract: dict[str, str | None] | None = None

    @classmethod
    def of(cls, instrument: Instrument, contract: dict[str, str | None] | None = None) -> InstrumentOut:
        data = {name: getattr(instrument, name) for name in INSTRUMENT_COLUMNS}
        brokers = {b: BrokerSymbolOut(**asdict(s)) for b, s in instrument.brokers.items()}
        return cls(**data, brokers=brokers, contract=contract)


class SourceStatusOut(BaseModel):
    source: str
    name: str
    role: Literal["primary", "broker"]
    has_account: bool
    up_to_date: bool
    files_date: date | None
    last_success_at: datetime | None
    last_attempt_at: datetime | None
    row_count: int | None
    source_rows: int | None
    raw_bytes: int | None
    gzip_bytes: int | None
    parquet_bytes: int | None
    new_count: int | None
    expired_count: int | None
    renamed_count: int | None
    mismatch_count: int | None
    duration_ms: int | None
    last_error: str | None
    last_error_at: datetime | None


class StatusOut(BaseModel):
    running: bool
    running_since: datetime | None
    running_sources: list[str]
    today: date
    current_date: date | None
    instrument_count: int | None
    sources: list[SourceStatusOut]


class RefreshIn(BaseModel):
    broker: str | None = None


class SearchOut(BaseModel):
    date: date
    brokers: list[str]
    results: list[InstrumentOut]
    truncated: bool
