from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta

from core.catalog.instrument_catalog import Catalog
from core.catalog.instruments import Instrument
from core.marketdata.daily import INDEX_SEGMENTS, INDICES, START, STOCK_SEGMENT
from core.marketdata.history import DAILY, WorkItem, calendar_segment, closed_through
from core.marketdata.plan import BrokerToken
from core.scheduling.market_calendar import IST, Calendar

from ..database.daily import DailyEntry


def index_names(catalog: Catalog) -> dict[str, str]:
    return {
        item.underlying_key: name.upper()
        for (_segment, name), item in catalog.underlyings.items()
        if name.upper() in INDICES and item.underlying_key
    }


def daily_entries(wanted: Sequence[Instrument], names: Mapping[str, str] | None = None) -> list[DailyEntry]:
    out: list[DailyEntry] = []
    for instrument in wanted:
        name = (instrument.name or "").upper()
        if instrument.instrument_type == "INDEX" and instrument.segment in INDEX_SEGMENTS:
            name = (names or {}).get(instrument.key, name)
            kept = name in INDICES
        else:
            kept = instrument.instrument_type == "EQ" and instrument.segment == STOCK_SEGMENT
        if kept:
            out.append(DailyEntry(instrument.key, instrument.segment, name))
    return out


def daily_target(calendar: Calendar, key: str, now: datetime) -> date:
    yesterday = now.astimezone(IST).date() - timedelta(days=1)
    return min(closed_through(calendar, calendar_segment(key), now), yesterday)


def daily_items(
    entries: Sequence[DailyEntry],
    through: Mapping[str, date | None],
    calendar: Calendar,
    now: datetime,
    tokens: Callable[[str], dict[str, BrokerToken]],
) -> tuple[list[WorkItem], list[str]]:
    targets: dict[str, date] = {}
    out: list[WorkItem] = []
    unlisted: list[str] = []
    for entry in entries:
        segment = calendar_segment(entry.key)
        if segment not in targets:
            targets[segment] = daily_target(calendar, entry.key, now)
        end = targets[segment]
        last = through.get(entry.key)
        start = last + timedelta(days=1) if last is not None else START
        if start > end:
            continue
        found = tokens(entry.key)
        if not found:
            unlisted.append(entry.name)
            continue
        out.append(WorkItem(entry.key, entry.name, DAILY, start, end, stop_on_empty=True, tokens=found))
    return out, unlisted
