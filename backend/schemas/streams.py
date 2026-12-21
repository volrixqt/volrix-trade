from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from core.streams.resolve import DEFAULT_STRIKES, FUTURE_DEFAULT, OPTION_DEFAULT

MAX_CUSTOM = 1000


class RuleIn(BaseModel):
    rule: str = "nearest"
    count: int = 1
    monthly: int = 0
    weekly: int = 0


class RuleOut(RuleIn):
    label: str


class SelectionIn(BaseModel):
    name: str = Field("", max_length=80)
    kind: str
    enabled: bool = True
    underlyings: list[str] = Field(default_factory=list, max_length=500)
    all_underlyings: bool = False
    universes: list[str] = Field(default_factory=list, max_length=20)
    include_options: bool = True
    option_expiry: RuleIn = RuleIn(rule=OPTION_DEFAULT.rule, count=OPTION_DEFAULT.count)
    include_futures: bool = False
    future_expiry: RuleIn = RuleIn(rule=FUTURE_DEFAULT.rule, count=FUTURE_DEFAULT.count)
    strikes: int = DEFAULT_STRIKES
    all_strikes: bool = False
    include_underlying: bool = True
    accounts: list[int] = Field(default_factory=list, max_length=20)
    backup_account_id: int | None = None
    hot_backup: bool = True


class SelectionPatch(BaseModel):
    name: str | None = Field(None, max_length=80)
    enabled: bool | None = None
    underlyings: list[str] | None = Field(None, max_length=500)
    all_underlyings: bool | None = None
    universes: list[str] | None = Field(None, max_length=20)
    include_options: bool | None = None
    option_expiry: RuleIn | None = None
    include_futures: bool | None = None
    future_expiry: RuleIn | None = None
    strikes: int | None = None
    all_strikes: bool | None = None
    include_underlying: bool | None = None
    accounts: list[int] | None = Field(None, max_length=20)
    backup_account_id: int | None = None
    hot_backup: bool | None = None


class SelectionOut(BaseModel):
    id: int
    name: str
    kind: str
    kind_name: str
    enabled: bool
    position: int
    underlyings: list[str]
    all_underlyings: bool
    universes: list[str]
    include_options: bool
    option_expiry: RuleOut
    include_futures: bool
    future_expiry: RuleOut
    strikes: int
    all_strikes: bool
    include_underlying: bool
    accounts: list[int]
    backup_account_id: int | None
    hot_backup: bool
    created_at: datetime
    updated_at: datetime


class OrderIn(BaseModel):
    ids: list[int] = Field(max_length=500)


class UnderlyingOption(BaseModel):
    name: str
    segment: str
    lot_size: int | None
    nearest_expiry: date | None
    options: bool
    futures: bool
    volrix: bool = True


class KindOut(BaseModel):
    kind: str
    name: str
    description: str
    underlyings: list[UnderlyingOption]


class StreamLimitsOut(BaseModel):
    broker: str
    name: str
    connections: int
    per_connection: int
    total: int
    unit: str
    verified: bool
    oi: dict[str, str]
    note: str
    sources: list[str]
    recommended: bool = True
    caution: str = ""


class StreamAccountOut(BaseModel):
    id: int
    label: str
    broker: str
    broker_name: str
    logged_in: bool
    capacity: int
    verified: bool
    no_oi: list[str]
    oi_unverified: list[str]
    recommended: bool = True
    caution: str = ""


class UnstreamableAccountOut(BaseModel):
    id: int
    label: str
    broker: str
    broker_name: str
    reason: str


class RuleChoice(BaseModel):
    rule: str
    label: str
    takes_count: bool


class CatalogOut(BaseModel):
    date: date | None
    kinds: list[KindOut]
    rules: list[RuleChoice]
    defaults: dict[str, int | RuleIn]
    max_strikes: int
    brokers: list[StreamLimitsOut]
    accounts: list[StreamAccountOut]
    unstreamable: list[UnstreamableAccountOut] = []


class UniverseOut(BaseModel):
    key: str
    name: str
    kind: Literal["index", "fo", "custom"]
    source: str | None
    count: int
    mapped: int | None
    fetched_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None


class UniverseMember(BaseModel):
    symbol: str
    key: str | None
    name: str | None


class UniverseDetail(UniverseOut):
    members: list[UniverseMember]


class UniversesOut(BaseModel):
    running: bool
    items: list[UniverseOut]


class CustomIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    keys: list[str] = Field(max_length=MAX_CUSTOM)


class CustomPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    keys: list[str] | None = Field(None, max_length=MAX_CUSTOM)


class PreviewIn(BaseModel):
    draft: SelectionIn | None = None
    draft_id: int | None = None
    drafts: list[SelectionIn] = Field(default_factory=list, max_length=40)
    quotes: bool = True


class ExpiryPreview(BaseModel):
    expiry: date
    monthly: bool
    atm: Decimal | None
    reference: str | None
    price: Decimal | None
    strikes: int
    below: int
    above: int
    instruments: int
    estimated: bool


class UnderlyingPreview(BaseModel):
    name: str
    segment: str
    reference: str | None
    price: Decimal | None
    quoted_by: int | None
    expiries: list[ExpiryPreview]
    futures: list[date]
    greeks_futures: list[date]
    instruments: int
    estimated: bool
    perpetual: str | None = None


class AccountCount(BaseModel):
    account_id: int
    count: int


class BackupPreview(BaseModel):
    account_id: int
    primary_id: int | None
    needed: int
    spare: int
    unavailable: int
    ok: bool
    logged_in: bool


class OverlapOut(BaseModel):
    id: int | None
    name: str
    count: int


class UnlistedOut(BaseModel):
    name: str
    expiry: date | None
    kind: str
    count: int
    low: Decimal | None
    high: Decimal | None
    nearest: int | None


class SelectionPreview(BaseModel):
    id: int | None
    draft: bool
    name: str
    kind: str
    enabled: bool
    listed: int
    instruments: int
    duplicates: int
    shared: int
    deduplicated: int
    per_account: list[AccountCount]
    unassigned: int
    unavailable: int
    unavailable_by: dict[str, int] = {}
    unlisted: list[UnlistedOut] = []
    listed_by: dict[int, int] = {}
    unavailable_listed_by: dict[int, int] = {}
    trimmed: int = 0
    trimmed_by: dict[str, int] = {}
    kept: dict[str, int] = {}
    greeks_added: int
    estimated: bool
    underlyings: list[UnderlyingPreview]
    backup: BackupPreview | None
    warnings: list[str]
    errors: list[str]
    overlaps: list[OverlapOut] = []


class Sample(BaseModel):
    key: str
    symbol: str
    selection: str


class AccountPreview(BaseModel):
    id: int
    label: str
    broker: str
    broker_name: str
    logged_in: bool
    instruments: int
    used: int
    capacity: int
    per_connection: int
    connections: int
    max_connections: int
    unit: str
    verified: bool
    oi: dict[str, str]
    no_oi: list[str]
    oi_unverified: list[str]
    segments: dict[str, int]
    samples: list[Sample]
    hot_backup: int = 0
    hot_instruments: int = 0


class Totals(BaseModel):
    listed: int
    streamed: int
    deduplicated: int
    unassigned: int
    greeks_added: int
    estimated: bool


class QuoteSource(BaseModel):
    key: str
    underlying: str
    price: Decimal
    account_id: int
    broker: str


class AlwaysOnInstrument(BaseModel):
    key: str
    symbol: str
    account_id: int | None


class AlwaysOnPreview(BaseModel):
    instruments: list[AlwaysOnInstrument]
    warnings: list[str]


class PreviewOut(BaseModel):
    date: date
    trading_days: dict[str, date]
    live: bool
    totals: Totals
    always_on: AlwaysOnPreview
    selections: list[SelectionPreview]
    accounts: list[AccountPreview]
    quotes: list[QuoteSource]
    warnings: list[str]
