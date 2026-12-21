from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Executor, ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

from core.catalog import delta_products, instruments
from core.catalog.instrument_lookup import CACHE_SIZE, Candidate, InstrumentLookup

log = logging.getLogger("volrix.engine")

LOOKUP_THREADS = 2
WARM_THREADS = 1

T = TypeVar("T")


class Instruments:
    def __init__(
        self,
        lookup: InstrumentLookup,
        products: delta_products.DeltaProducts | None,
        generation: tuple[int, int] = (0, 0),
        executor: Executor | None = None,
        warmer: Executor | None = None,
    ) -> None:
        self.lookup = lookup
        self.products = products
        self.generation = generation
        self.executor = executor
        self.warmer = warmer
        self.warming: set[asyncio.Future] = set()

    async def _off_loop(self, call: Callable[..., T], *args: Any) -> T:
        return await asyncio.get_running_loop().run_in_executor(self.executor, call, *args)

    def _delta(self, key: str) -> instruments.Instrument | None:
        return self.products.instrument(key) if self.products is not None else None

    def get(self, key: str) -> instruments.Instrument | None:
        if delta_products.is_delta_key(key):
            return self._delta(key)
        return self.lookup.get(key)

    async def fetch(self, key: str, broker: str | None = None) -> instruments.Instrument | None:
        return (await self.fetch_many([key], chains=True, broker=broker)).get(key)

    async def fetch_many(
        self, keys: Iterable[str], *, chains: bool = False, broker: str | None = None
    ) -> dict[str, instruments.Instrument | None]:
        found: dict[str, instruments.Instrument | None] = {}
        rest: list[str] = []
        for key in keys:
            if delta_products.is_delta_key(key):
                found[key] = self._delta(key)
            else:
                rest.append(key)
        if rest:
            cached, missing = self.lookup.cached(rest, broker)
            found.update(cached)
            if missing:
                loaded = await self._off_loop(self.lookup.get_many, missing, broker)
                found.update(loaded)
                if chains:
                    self._warm_later(
                        [item for item in loaded.values() if item is not None and item.expiry], broker
                    )
        return found

    def _warm_later(self, items: list[instruments.Instrument], broker: str | None = None) -> None:
        if not items:
            return
        future = asyncio.get_running_loop().run_in_executor(
            self.warmer or self.executor, self.lookup.warm_chains, items, broker
        )
        self.warming.add(future)
        future.add_done_callback(self.warming.discard)

    async def candidates(
        self, broker: str, tokens: Iterable[str], symbols: Iterable[str]
    ) -> list[Candidate] | None:
        return await self._off_loop(self.lookup.broker_candidates, broker, list(tokens), list(symbols))


class InstrumentHolder:
    def __init__(self, data_dir: str, *, cache_size: int = CACHE_SIZE) -> None:
        self.data_dir = data_dir
        self.lookup = InstrumentLookup(data_dir, cache_size=cache_size)
        self.executor = ThreadPoolExecutor(LOOKUP_THREADS, thread_name_prefix="instruments")
        self.warmer = ThreadPoolExecutor(WARM_THREADS, thread_name_prefix="instrument-warm")
        self.delta = delta_products.ProductsCache(data_dir)
        self._products: delta_products.DeltaProducts | None = None
        self._products_version = 0
        self._view: Instruments | None = None

    def __call__(self) -> Instruments | None:
        products = self.delta.current()
        if self.lookup.files is None and products is None:
            return None
        if products is not self._products:
            self._products = products
            self._products_version += 1
        generation = (self.lookup.generation, self._products_version)
        view = self._view
        if view is None or view.generation != generation:
            view = self._view = Instruments(self.lookup, products, generation, self.executor, self.warmer)
        return view

    def stale(self) -> bool:
        return self.lookup.stale()

    async def load(self, *, force: bool = False) -> None:
        if instruments.current_dir(self.data_dir) is None:
            log.warning("No instrument files yet; orders are rejected until the first refresh")
            return
        before = self.lookup.stats()
        underlyings = self.lookup.underlyings()
        loop = asyncio.get_running_loop()
        if not await loop.run_in_executor(self.executor, partial(self.lookup.refresh, force=force)):
            return
        files = self.lookup.files
        count = await loop.run_in_executor(self.executor, self.lookup.count)
        log.info(
            "Using %s instruments from %s (%s, brokers %s); lookup cache cleared "
            "(%d entries, %d hits and %d misses so far)",
            "an unknown number of" if count is None else count,
            files.folder,
            files.day,
            ", ".join(files.brokers),
            before["size"],
            before["hits"],
            before["misses"],
        )
        if underlyings:
            started = time.perf_counter()
            warmed = await loop.run_in_executor(self.executor, self.lookup.warm_underlyings, underlyings)
            log.info(
                "Warmed the lookup cache with %d contracts of the nearest expiries of %d underlying(s) in %.0f ms",
                warmed,
                len(underlyings),
                (time.perf_counter() - started) * 1000,
            )

    async def warm(self, keys: Iterable[str]) -> int:
        wanted = [key for key in dict.fromkeys(keys) if key and not delta_products.is_delta_key(key)]
        if not wanted or self.lookup.files is None:
            return 0
        started = time.perf_counter()
        warmed = await asyncio.get_running_loop().run_in_executor(self.executor, self.lookup.warm, wanted)
        log.info(
            "Warmed the lookup cache with %d contracts around %d instrument(s) in %.0f ms",
            warmed,
            len(wanted),
            (time.perf_counter() - started) * 1000,
        )
        return warmed

    def close(self) -> None:
        self.warmer.shutdown(wait=True, cancel_futures=True)
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.lookup.close()
