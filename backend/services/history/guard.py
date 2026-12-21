from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from core.catalog.delta_products import DeltaProducts
from core.catalog.instrument_catalog import Catalog
from core.marketdata.wanted import trading_days, wanted_instruments
from core.streams import Universe

from ...database import history as queries
from ...database.calendar_store import current_calendar
from ...database.session import utcnow
from ...models import Strategy
from ..instruments import delta as delta_master
from ..instruments.instrument_discovery import catalogs
from ..streams.needs import needed_selections, running_strategies, wanted
from ..streams.preview import load_universes
from .inputs import sources

log = logging.getLogger("volrix.history")


def strategy_keys(
    catalog: Catalog,
    rows: Sequence[Strategy],
    universes: Mapping[str, Universe],
    days: Mapping[str, date],
    greeks: bool,
    products: DeltaProducts | None = None,
) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for row in rows:
        selections = needed_selections(wanted([row]))
        if not selections:
            continue
        instruments, _, _ = wanted_instruments(
            catalog, selections, universes, days, greeks, products, always_on=False
        )
        out[row.name] = {instrument.key for instrument in instruments}
    return out


async def open_leg_keys(db: AsyncSession, rows: Sequence[Strategy]) -> dict[str, set[str]]:
    names = {str(row.id): row.name for row in rows}
    out: dict[str, set[str]] = {}
    if not names:
        return out
    legs = await queries.open_legs_of(db, names)
    for strategy_id, key in legs:
        out.setdefault(names[strategy_id], set()).add(key)
    return out


async def _resolved_keys(db: AsyncSession, rows: Sequence[Strategy]) -> dict[str, set[str]]:
    try:
        catalog = await asyncio.to_thread(catalogs.get)
    except Exception:
        log.warning("No instrument list, so running strategies' history needs come from open legs only")
        return {}
    now = utcnow()
    universes = await load_universes(db)
    _, settings = await sources(db)
    calendar = await current_calendar(db, now)
    products = await asyncio.to_thread(delta_master.current)
    days = trading_days(calendar, catalog.day, now)
    return await asyncio.to_thread(strategy_keys, catalog, rows, universes, days, settings.greeks, products)


async def running_needs(db: AsyncSession) -> dict[str, list[str]]:
    rows = sorted(await running_strategies(db), key=lambda row: row.name)
    if not rows:
        return {}
    found = await open_leg_keys(db, rows)
    for name, keys in (await _resolved_keys(db, rows)).items():
        found.setdefault(name, set()).update(keys)
    needs: dict[str, list[str]] = {}
    for row in rows:
        for key in sorted(found.get(row.name, ())):
            needs.setdefault(key, []).append(row.name)
    return needs


__all__ = ["open_leg_keys", "running_needs", "strategy_keys"]
