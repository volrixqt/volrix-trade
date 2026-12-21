from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import date, datetime

from ..catalog.delta_products import DeltaProducts
from ..catalog.instrument_catalog import Catalog
from ..catalog.instruments import Instrument
from ..scheduling.market_calendar import BSE_EQ, BSE_FO, DELTA_FO, MCX_FO, NSE_EQ, NSE_FO, Calendar
from ..streams import Resolver, Selection, Universe, always_on_instruments
from .history import SERIES_RANKS

log = logging.getLogger("volrix.history")

CALENDAR_SEGMENTS = (NSE_EQ, NSE_FO, BSE_FO, MCX_FO, BSE_EQ, DELTA_FO)
SERIES_SEGMENTS = (NSE_FO, BSE_FO, MCX_FO)


def trading_days(calendar: Calendar, catalog_day: date, now: datetime) -> dict[str, date]:
    return {
        segment: max(calendar.session_date(segment, now), catalog_day)
        for segment in CALENDAR_SEGMENTS
        if segment in calendar.hours
    }


def wanted_instruments(
    catalog: Catalog,
    selections: Sequence[Selection],
    universes: Mapping[str, Universe],
    days: Mapping[str, date],
    greeks: bool,
    delta_products: DeltaProducts | None = None,
    always_on: bool = True,
) -> tuple[list[Instrument], set[str], list[str]]:
    found: dict[str, Instrument] = {}
    always = always_on_instruments(catalog) if always_on else []
    for instrument in always:
        found.setdefault(instrument.key, instrument)
    warnings: list[str] = []
    underlyings: dict[str, set[str]] = {}
    resolver = Resolver(catalog, trading_days=days, delta_products=delta_products)
    for selection in selections:
        if not selection.enabled:
            continue
        try:
            resolved = resolver.resolve(selection, {}, universes, greeks=greeks, all_strikes=True)
        except Exception:
            log.exception("Couldn't resolve %s for history", selection.label)
            warnings.append(f"{selection.label}: couldn't work out its instruments.")
            continue
        warnings.extend(f"{selection.label}: {e}" for e in resolved.errors)
        for key in resolved.keys:
            found.setdefault(key, resolved.instruments[key])
        for under in resolved.underlyings:
            if under.segment in SERIES_SEGMENTS:
                underlyings.setdefault(under.segment, set()).add(under.name)
    for instrument in nearest_futures(catalog, underlyings, days):
        found.setdefault(instrument.key, instrument)
    return list(found.values()), {i.key for i in always}, warnings


def nearest_futures(
    catalog: Catalog, underlyings: Mapping[str, set[str]], days: Mapping[str, date]
) -> list[Instrument]:
    out: list[Instrument] = []
    for segment, names in sorted(underlyings.items()):
        day = days.get(segment, catalog.day)
        picks: dict[str, set[date]] = {}
        for name in sorted(names):
            item = catalog.underlyings.get((segment, name))
            if item is None:
                continue
            expiries = sorted({info.expiry for info in item.expiries.get("FUT", []) if info.expiry >= day})
            if expiries:
                picks[name] = set(expiries[:SERIES_RANKS])
        if not picks:
            continue
        every = sorted(set().union(*picks.values()))
        for instrument in catalog.contracts(segment, sorted(picks), every, types=("FUT",)):
            if instrument.expiry in picks.get(instrument.name, ()):
                out.append(instrument)
    return out
