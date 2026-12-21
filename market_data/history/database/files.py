from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from functools import cache

from core.catalog.delta_products import DeltaProducts, ProductsCache
from core.catalog.instrument_catalog import Catalog, CatalogCache, kept_days
from core.catalog.instruments import Instrument

from ..config.store import data_dir

CANDLES_DIR = "candles/1m"
GREEKS_DIR = "greeks/1m"


@cache
def catalogs() -> CatalogCache:
    return CatalogCache(data_dir(), keep=2)


def catalog() -> Catalog:
    return catalogs().get()


def previous_catalog(day: date) -> Catalog | None:
    earlier = [kept for kept in kept_days(data_dir()) if kept < day]
    if not earlier:
        return None
    try:
        return catalogs().get(earlier[-1])
    except Exception:
        return None


def listed_with_previous(listed: Catalog, keys: Sequence[str]) -> dict[str, Instrument]:
    found = listed.get_many(keys)
    missing = [key for key in keys if key not in found]
    if missing:
        older = previous_catalog(listed.day)
        if older is not None:
            found.update(older.get_many(missing))
    return found


@cache
def products_cache() -> ProductsCache:
    return ProductsCache(data_dir())


def delta_products() -> DeltaProducts | None:
    return products_cache().current()


def saved_days() -> Callable[[date], bool]:
    candles, greeks = data_dir() / CANDLES_DIR, data_dir() / GREEKS_DIR

    def saved(day: date) -> bool:
        name = f"{day.isoformat()}.parquet"
        return (candles / name).is_file() and (greeks / name).is_file()

    return saved
