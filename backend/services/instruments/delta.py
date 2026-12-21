from __future__ import annotations

from functools import cache

from core.catalog.delta_products import DeltaProduct, DeltaProducts, ProductsCache

from ...config.settings import settings
from ...schemas.instruments import InstrumentOut


@cache
def products_cache() -> ProductsCache:
    return ProductsCache(settings.data_dir)


def current() -> DeltaProducts | None:
    return products_cache().current()


def out(product: DeltaProduct) -> InstrumentOut:
    return InstrumentOut.of(product.instrument(), contract=product.contract())
