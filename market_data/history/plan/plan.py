from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from brokers.shared.capabilities import INDEX_CODES
from brokers.shared.history import HISTORY
from core.catalog.delta_products import DeltaProducts, is_delta_key, product_id_of
from core.catalog.instrument_catalog import Catalog
from core.catalog.instruments import Instrument
from core.marketdata.history import (
    FUTURE,
    KIND_OF_TYPE,
    KINDS,
    OPTION,
    SERIES_RANKS,
    WorkItem,
    calendar_segment,
    closed_through,
)
from core.marketdata.plan import BrokerToken
from core.marketdata.plan_inputs import Source
from core.marketdata.settings import MarketDataSettings
from core.marketdata.wanted import SERIES_SEGMENTS
from core.scheduling.market_calendar import DELTA_FO, IST, Calendar
from core.streams.delta import index_key as delta_index_key

from ..database.store import Meta, StoredInstrument

PUBLIC_SOURCES = {"delta": (0, "Delta Exchange (public data)")}
DELTA_PIECE_DAYS = 31
STALE_AFTER = 24 * 3600
SPOOL_PATTERNS = (
    "plan-*.json.gz",
    "plan-*.json.gz.partial",
    "chunk-*.csv",
    "greeks-in-*.parquet",
    "greeks-out-*.csv",
    "daily-*.csv",
)
SAMPLE = 6
FUTURE_LIFE = {"NSE_FO": 84, "BSE_FO": 84}
FINAL_TAIL_DAYS = 3


@dataclass
class Outcome:
    items: list[WorkItem] = field(default_factory=list)
    metas: list[Meta] = field(default_factory=list)
    expired: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    unlisted: list[str] = field(default_factory=list)


def tracked_series(
    wanted: Sequence[Instrument], days: Mapping[str, date]
) -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[Instrument]] = {}
    for instrument in wanted:
        if (
            instrument.instrument_type == "FUT"
            and instrument.segment in SERIES_SEGMENTS
            and instrument.expiry is not None
            and instrument.expiry >= days.get(instrument.segment, instrument.expiry)
        ):
            found.setdefault((instrument.segment, instrument.name), []).append(instrument)
    return {
        pair: [i.key for i in sorted(items, key=lambda i: (i.expiry, i.key))[:SERIES_RANKS]]
        for pair, items in found.items()
    }


def expired_futures(
    stored: Mapping[str, StoredInstrument], days: Mapping[str, date], today: date
) -> list[str]:
    return [
        key
        for key, row in stored.items()
        if row.kind == FUTURE
        and row.expiry is not None
        and row.expiry < days.get(calendar_segment(key), today)
    ]


def future_horizons(catalog: Catalog) -> dict[tuple[str, str], int]:
    out = {}
    for (segment, name), item in catalog.underlyings.items():
        expiries = [info.expiry for info in item.expiries.get("FUT", [])]
        if expiries:
            out[(segment, name)] = max((max(expiries) - catalog.day).days, 0)
    return out


def greek_spots(catalog: Catalog, metas: Sequence[Meta]) -> dict[tuple[str, str], str | None]:
    out: dict[tuple[str, str], str | None] = {}
    for meta in metas:
        if meta.kind == OPTION and (meta.segment, meta.name) not in out:
            if meta.segment == DELTA_FO:
                try:
                    out[(meta.segment, meta.name)] = delta_index_key(meta.name)
                except KeyError:
                    out[(meta.segment, meta.name)] = None
                continue
            item = catalog.underlyings.get((meta.segment, meta.name))
            out[(meta.segment, meta.name)] = item.underlying_key if item is not None else None
    return out


def broker_tokens(instrument: Instrument, brokers: Sequence[str]) -> dict[str, BrokerToken]:
    tokens = {}
    for broker in brokers:
        mapped = instrument.brokers.get(broker)
        if mapped is not None:
            tokens[broker] = BrokerToken(
                str(mapped.token), str(mapped.exchange), str(mapped.symbol), int(mapped.lot_size or 0)
            )
        elif (code := INDEX_CODES.get(broker, {}).get(instrument.key)) is not None:
            tokens[broker] = BrokerToken(str(code[2]), code[0], instrument.display_name or instrument.symbol)
    return tokens


def _meta(instrument: Instrument, kind: str) -> Meta:
    return Meta(
        instrument.key,
        instrument.segment,
        kind,
        instrument.symbol,
        instrument.name,
        instrument.instrument_type,
        instrument.expiry,
        instrument.strike,
        int(instrument.lot_size or 0),
    )


def _work_item(
    instrument: Instrument,
    kind: str,
    start: date,
    end: date,
    tokens: dict[str, BrokerToken],
    *,
    tail: bool = False,
) -> WorkItem:
    return WorkItem(
        key=instrument.key,
        symbol=instrument.display_name or instrument.symbol,
        kind=kind,
        start=start,
        end=end,
        lot_size=int(instrument.lot_size or 0),
        stop_on_empty=not tail,
        tokens=tokens,
    )


def plan_items(
    wanted: Sequence[Instrument],
    always_on: set[str],
    stored: Mapping[str, StoredInstrument],
    calendar: Calendar,
    settings: MarketDataSettings,
    now: datetime,
    days: Mapping[str, date],
    brokers: Sequence[str],
    horizons: Mapping[tuple[str, str], int] | None = None,
    listed: Mapping[str, Instrument] | None = None,
    launched: Mapping[str, date] | None = None,
) -> Outcome:
    out = Outcome()
    today = now.astimezone(IST).date()
    current = {i.key: i for i in wanted}
    stored = dict(stored)
    finishing: list[tuple[StoredInstrument, Instrument]] = []
    for key, row in list(stored.items()):
        day = days.get(calendar_segment(key), today)
        if row.expiry is not None and row.expiry < day:
            del stored[key]
            if row.kind != FUTURE or row.start_day is None or row.end_day is None:
                out.expired.append(key)
                continue
            master = (listed or {}).get(key)
            if row.end_day >= row.expiry or (today - row.expiry).days > FINAL_TAIL_DAYS:
                out.archived.append(key)
            elif master is None:
                continue
            elif master.symbol == row.symbol and master.expiry == row.expiry:
                finishing.append((row, master))
            else:
                out.archived.append(key)
            continue
        instrument = current.get(key)
        if instrument is not None and (row.symbol != instrument.symbol or row.expiry != instrument.expiry):
            if row.kind == FUTURE and row.start_day is not None:
                out.archived.append(key)
            else:
                out.replaced.append(key)
            del stored[key]
    targets: dict[str, date] = {}

    def target_of(segment: str) -> date:
        if segment not in targets:
            targets[segment] = closed_through(calendar, segment, now)
        return targets[segment]

    tails: list[WorkItem] = []
    fresh: list[tuple[int, int, WorkItem]] = []
    heads: list[WorkItem] = []
    for row, instrument in finishing:
        tokens = broker_tokens(instrument, brokers)
        out.metas.append(_meta(instrument, FUTURE))
        if brokers and not tokens:
            continue
        end = min(instrument.expiry, target_of(calendar_segment(instrument.key)))
        if row.end_day < end:
            tails.append(
                _work_item(instrument, FUTURE, row.end_day + timedelta(days=1), end, tokens, tail=True)
            )
    for position, instrument in enumerate(wanted):
        kind = KIND_OF_TYPE.get(instrument.instrument_type)
        if kind is None:
            continue
        segment = calendar_segment(instrument.key)
        if instrument.expiry is not None and instrument.expiry < days.get(segment, today):
            continue
        out.metas.append(_meta(instrument, kind))
        tokens = broker_tokens(instrument, brokers)
        if brokers and not tokens:
            out.unlisted.append(instrument.display_name or instrument.symbol)
            continue
        target = target_of(segment)
        days_back = settings.history_option_days if kind == OPTION else settings.history_equity_days
        depths = [HISTORY[b].depth_days for b in tokens if b in HISTORY]
        if depths and None not in depths:
            days_back = min(days_back, max(depths))
        lookback = today - timedelta(days=days_back)
        if kind == FUTURE and instrument.expiry is not None:
            life = FUTURE_LIFE.get(instrument.segment)
            if life is None:
                life = (horizons or {}).get((instrument.segment, instrument.name))
            if life is not None:
                lookback = max(lookback, instrument.expiry - timedelta(days=life))
        if launched and instrument.key in launched:
            lookback = max(lookback, launched[instrument.key])
        row = stored.get(instrument.key)
        if row is None or row.start_day is None or row.end_day is None:
            if lookback <= target:
                rank = 0 if instrument.key in always_on else 1 + KINDS.index(kind)
                fresh.append((rank, position, _work_item(instrument, kind, lookback, target, tokens)))
            continue
        if row.end_day < target:
            tails.append(
                _work_item(instrument, kind, row.end_day + timedelta(days=1), target, tokens, tail=True)
            )
        if lookback < row.start_day:
            heads.append(_work_item(instrument, kind, lookback, row.start_day - timedelta(days=1), tokens))
    out.items = tails + [entry[2] for entry in sorted(fresh, key=lambda e: (e[0], e[1]))] + heads
    return out


def clean_spool(folder: Path, now: float | None = None) -> int:
    cutoff = (now if now is not None else time.time()) - STALE_AFTER
    removed = 0
    for pattern in SPOOL_PATTERNS:
        for path in folder.glob(pattern):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def prepare_spool(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    clean_spool(folder)


def _sample(names: Sequence[str]) -> str:
    shown = ", ".join(names[:SAMPLE])
    return shown + (f" and {len(names) - SAMPLE} more" if len(names) > SAMPLE else "")


NO_ACCOUNT = "No logged-in account to download history from."


def summarise(
    outcome: Outcome,
    settings: MarketDataSettings,
    active: Sequence[Source],
    warnings: list[str],
    wanted: int,
    daily: int = 0,
) -> dict[str, Any]:
    warnings = list(warnings)
    if outcome.unlisted:
        warnings.append(
            f"{len(outcome.unlisted)} instrument(s) aren't listed by any account to download from "
            f"({_sample(outcome.unlisted)})."
        )
    reply: dict[str, Any] = {
        "ok": True,
        "id": None,
        "file": None,
        "items": 0,
        "daily": 0,
        "accounts": [[s.id, s.broker, s.label] for s in active],
        "warnings": warnings,
        "wanted": wanted,
        "expired_deleted": len(outcome.expired),
    }
    if not settings.history:
        return reply
    if not any(s.logged_in for s in active):
        return {"ok": False, "error": NO_ACCOUNT}
    return {**reply, "items": len(outcome.items), "daily": daily}


def contracts_per_coin(value: Decimal | None) -> int:
    if value is None or value <= 0:
        return 0
    per_coin = Decimal(1) / value
    return int(per_coin) if per_coin == per_coin.to_integral_value() and per_coin >= 1 else 0


def delta_pieces(item: WorkItem, days: int = DELTA_PIECE_DAYS) -> list[WorkItem]:
    if item.kind == OPTION or (item.end - item.start).days < days:
        return [item]
    out = []
    end = item.end
    while end >= item.start:
        start = max(item.start, end - timedelta(days=days - 1))
        out.append(replace(item, start=start, end=end))
        end = start - timedelta(days=1)
    return out


def launch_days(products: DeltaProducts | None) -> dict[str, date]:
    found = products.products.values() if products is not None else ()
    return {p.key: p.launch_time.astimezone(IST).date() for p in found if p.launch_time is not None}


def delta_details(outcome: Outcome, products: DeltaProducts | None) -> tuple[list[WorkItem], list[Meta]]:
    found = products.products if products is not None else {}

    def product(key: str):
        number = product_id_of(key) if is_delta_key(key) else None
        return found.get(number) if number is not None else None

    items = []
    for item in outcome.items:
        token = item.tokens.get("delta")
        listed = product(item.key)
        if token is not None and listed is not None:
            per_coin = contracts_per_coin(listed.contract_value)
            item = replace(item, tokens={**item.tokens, "delta": replace(token, lot_size=per_coin)})
        items.extend(delta_pieces(item) if token is not None else [item])
    metas = []
    for meta in outcome.metas:
        listed = product(meta.key)
        if listed is not None:
            changes = {}
            if listed.settlement_time is not None:
                changes["expiry_ms"] = int(listed.settlement_time.timestamp()) * 1000
            if listed.contract_value:
                changes["contract_value"] = float(listed.contract_value)
            if changes:
                meta = replace(meta, **changes)
        metas.append(meta)
    return items, metas
