from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

from .instruments import (
    BROKER_IDS,
    INSTRUMENT_COLUMNS,
    INSTRUMENTS_FILE,
    BrokerSymbol,
    Instrument,
    current_dir,
    symbols_file,
)

log = logging.getLogger("volrix.instruments.lookup")

CACHE_SIZE = 4096
DUCKDB_THREADS = 2
RETRY_DELAY = 0.05
WHITESPACE = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0                　"
MAPPING_COLUMNS = ("symbol", "token", "exchange", "lot_size", "freeze_qty", "qty_multiplier")

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Files:
    folder: Path
    day: date
    brokers: tuple[str, ...]
    signature: tuple


@dataclass(frozen=True, slots=True)
class Candidate:
    position: int
    key: str
    mapping: BrokerSymbol


def signature(folder: Path) -> tuple:
    try:
        return tuple(sorted((p.name, p.stat().st_mtime_ns) for p in folder.glob("*.parquet")))
    except OSError:
        return ()


def _key_filter(keys: list[str]) -> tuple[str, list[Any]]:
    if len(keys) == 1:
        return "key = ?", [keys[0]]
    return "key IN (SELECT unnest(?::VARCHAR[]))", [keys]


class InstrumentLookup:
    def __init__(self, data_dir: Path | str, *, cache_size: int = CACHE_SIZE) -> None:
        self.data_dir = data_dir
        self.cache_size = cache_size
        self.files: Files | None = None
        self.generation = 0
        self.hits = 0
        self.misses = 0
        self._cache: OrderedDict[str, Instrument | None] = OrderedDict()
        self._partial: OrderedDict[tuple[str, str], Instrument | None] = OrderedDict()
        self._chains: dict[tuple, str] = {}
        self._lock = threading.Lock()
        self._con: Any = None
        self._rejected: tuple[Path, tuple] | None = None

    @property
    def folder(self) -> Path | None:
        files = self.files
        return files.folder if files is not None else None

    def stale(self) -> bool:
        folder = current_dir(self.data_dir)
        if folder is None:
            return False
        files = self.files
        sig = signature(folder)
        if self._rejected == (folder, sig):
            return False
        if files is None or files.folder != folder:
            return True
        return sig != files.signature

    def refresh(self, *, force: bool = False) -> bool:
        folder = current_dir(self.data_dir)
        if folder is None:
            return False
        sig = signature(folder)
        files = self.files
        if not force and files is not None and files.folder == folder and files.signature == sig:
            return False
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            log.warning("Ignored the instrument folder %s: its name isn't a date", folder)
            return False
        brokers = tuple(b for b in BROKER_IDS if (folder / symbols_file(b)).is_file())
        problem = self._unreadable(folder, brokers)
        if problem is not None:
            self._rejected = (folder, sig)
            log.warning(
                "Kept %s: the instrument files in %s can't be read (%s)",
                files.folder if files is not None else "no instrument files",
                folder,
                problem,
            )
            return False
        self._rejected = None
        with self._lock:
            self.files = Files(folder, day, brokers, sig)
            self._cache.clear()
            self._partial.clear()
            self._chains.clear()
            self.generation += 1
        return True

    def _unreadable(self, folder: Path, brokers: tuple[str, ...]) -> str | None:
        paths = [folder / INSTRUMENTS_FILE, *(folder / symbols_file(b) for b in brokers)]
        try:
            with self._cursor() as cur:
                for path in paths:
                    cur.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"
        return None

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._cache),
                "limit": self.cache_size,
                "hits": self.hits,
                "misses": self.misses,
                "generation": self.generation,
            }

    def cached(
        self, keys: Iterable[str], broker: str | None = None
    ) -> tuple[dict[str, Instrument | None], list[str]]:
        found: dict[str, Instrument | None] = {}
        missing: list[str] = []
        with self._lock:
            self._take(keys, broker, found, missing)
        return found, missing

    def _take(
        self, keys: Iterable[str], broker: str | None, found: dict[str, Instrument | None], missing: list[str]
    ) -> None:
        for key in dict.fromkeys(keys):
            if key in self._cache:
                self._cache.move_to_end(key)
                self.hits += 1
                found[key] = self._cache[key]
            elif broker is not None and (key, broker) in self._partial:
                self._partial.move_to_end((key, broker))
                self.hits += 1
                found[key] = self._partial[(key, broker)]
            else:
                missing.append(key)

    def get(self, key: str, broker: str | None = None) -> Instrument | None:
        return self.get_many([key], broker).get(key)

    def get_many(self, keys: Iterable[str], broker: str | None = None) -> dict[str, Instrument | None]:
        found: dict[str, Instrument | None] = {}
        missing: list[str] = []
        with self._lock:
            files, generation = self.files, self.generation
            self._take(keys, broker, found, missing)
            self.misses += len(missing)
        if not missing:
            return found
        if files is None:
            found.update(dict.fromkeys(missing))
            return found
        only = self._only(files, broker)
        loaded = self._read(
            files,
            lambda cur: self._instruments(cur, files, missing)
            if only is None
            else self._instruments(cur, files, missing, False, only),
        )
        if loaded is None:
            return found
        result = {key: loaded.get(key) for key in missing}
        if only is None:
            self._keep(generation, loaded, result)
        else:
            self._keep_partial(generation, broker, loaded, result)
        found.update(result)
        return found

    @staticmethod
    def _only(files: Files, broker: str | None) -> tuple[str, ...] | None:
        if broker is None:
            return None
        return (broker,) if broker in files.brokers else ()

    def _keep_partial(
        self,
        generation: int,
        broker: str,
        loaded: dict[str, Instrument],
        wanted: dict[str, Instrument | None],
    ) -> int:
        related = [(key, item) for key, item in loaded.items() if key not in wanted]
        if len(related) > self.cache_size // 2:
            related = []
        kept = 0
        with self._lock:
            if self.generation != generation:
                return 0
            for key, instrument in [*related, *wanted.items()]:
                if key in self._cache:
                    continue
                kept += (key, broker) not in self._partial
                self._partial[(key, broker)] = instrument
                self._partial.move_to_end((key, broker))
            while len(self._partial) > self.cache_size:
                self._partial.popitem(last=False)
        return kept

    def _keep(
        self, generation: int, loaded: dict[str, Instrument], wanted: dict[str, Instrument | None]
    ) -> int:
        related = [(key, item) for key, item in loaded.items() if key not in wanted]
        if len(related) > self.cache_size // 2:
            related = []
        kept = 0
        with self._lock:
            if self.generation != generation:
                return 0
            for key, instrument in related:
                if key not in self._cache:
                    self._cache[key] = instrument
                    kept += 1
            for key, instrument in wanted.items():
                kept += key not in self._cache
                self._cache[key] = instrument
                self._cache.move_to_end(key)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return kept

    def warm(self, keys: Iterable[str]) -> int:
        found = self.get_many([key for key in dict.fromkeys(keys) if key])
        return self.warm_chains([item for item in found.values() if item is not None])

    def warm_chains(self, items: Iterable[Instrument], broker: str | None = None) -> int:
        chains = {(i.segment, i.name, i.expiry): i.key for i in items if i is not None and i.expiry is not None}
        with self._lock:
            files, generation = self.files, self.generation
            todo = {
                chain: key
                for chain, key in chains.items()
                if chain not in self._chains and (chain, broker) not in self._chains
            }
        if files is None or not todo:
            return 0
        only = self._only(files, broker)
        keys = list(todo.values())
        loaded = self._read(
            files,
            lambda cur: self._instruments(cur, files, keys, True)
            if only is None
            else self._instruments(cur, files, keys, True, only),
        )
        if not loaded:
            return 0
        with self._lock:
            if self.generation == generation:
                self._chains.update(todo if only is None else {(chain, broker): key for chain, key in todo.items()})
        if only is None:
            return self._keep(generation, loaded, {})
        return self._keep_partial(generation, broker, loaded, {})

    def underlyings(self) -> list[tuple[str, str]]:
        with self._lock:
            items = list(self._cache.values())
        return sorted(
            {(item.segment, item.name) for item in items if item is not None and item.expiry is not None}
        )

    def warm_underlyings(self, underlyings: Iterable[tuple[str, str]]) -> int:
        wanted = sorted({f"{segment}|{name}" for segment, name in underlyings})
        with self._lock:
            files, generation = self.files, self.generation
        if files is None or not wanted:
            return 0
        loaded = self._read(files, lambda cur: self._nearest(cur, files, wanted))
        if not loaded:
            return 0
        kept = dict(list(loaded.items())[: self.cache_size // 2])
        with self._lock:
            if self.generation == generation and len(kept) == len(loaded):
                self._chains.update({(i.segment, i.name, i.expiry): i.key for i in kept.values()})
        return self._keep(generation, {}, kept)

    def count(self) -> int | None:
        files = self.files
        if files is None:
            return None
        path = str(files.folder / INSTRUMENTS_FILE)
        return self._read(
            files, lambda cur: cur.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0]
        )

    def broker_candidates(
        self, broker: str, tokens: Iterable[str], symbols: Iterable[str]
    ) -> list[Candidate] | None:
        files = self.files
        if files is None:
            return []
        if broker not in files.brokers:
            return []
        tokens, symbols = sorted(set(tokens)), sorted(set(symbols))
        if not tokens and not symbols:
            return []
        return self._read(files, lambda cur: self._candidates(cur, files, broker, tokens, symbols))

    def close(self) -> None:
        with self._lock:
            con, self._con = self._con, None
        if con is not None:
            con.close()

    def _cursor(self) -> Any:
        with self._lock:
            if self._con is None:
                import duckdb

                self._con = duckdb.connect(
                    config={"threads": DUCKDB_THREADS, "enable_external_file_cache": False}
                )
            return self._con.cursor()

    def _read(self, files: Files, run: Callable[[Any], T]) -> T | None:
        for attempt in (1, 2):
            try:
                with self._cursor() as cur:
                    return run(cur)
            except Exception as exc:
                if attempt == 2:
                    log.warning(
                        "Couldn't read the instrument files in %s (%s: %s); treating the lookup as not found",
                        files.folder,
                        type(exc).__name__,
                        exc,
                    )
                    return None
                time.sleep(RETRY_DELAY)
        return None

    @staticmethod
    def _instruments(
        cur: Any, files: Files, keys: list[str], chains: bool = False, brokers: tuple[str, ...] | None = None
    ) -> dict[str, Instrument]:
        columns = ", ".join(INSTRUMENT_COLUMNS)
        where, params = _key_filter(keys)
        path = str(files.folder / INSTRUMENTS_FILE)
        if chains:
            rows = cur.execute(
                f"WITH t AS (SELECT file_row_number, {columns} FROM read_parquet(?, file_row_number = true)) "
                f"SELECT * FROM t WHERE {where} OR (expiry IS NOT NULL AND (segment, name, expiry) IN "
                f"(SELECT (segment, name, expiry) FROM t WHERE expiry IS NOT NULL AND {where}))",
                [path, *params, *params],
            ).fetchall()
        else:
            rows = cur.execute(
                f"SELECT file_row_number, {columns} FROM read_parquet(?, file_row_number = true) WHERE {where}",
                [path, *params],
            ).fetchall()
        return InstrumentLookup._with_brokers(cur, files, rows, brokers)

    @staticmethod
    def _nearest(cur: Any, files: Files, underlyings: list[str]) -> dict[str, Instrument]:
        columns = ", ".join(INSTRUMENT_COLUMNS)
        rows = cur.execute(
            f"SELECT file_row_number, {columns} FROM read_parquet(?, file_row_number = true) "
            "WHERE expiry >= ? AND segment || '|' || name IN (SELECT unnest(?::VARCHAR[])) "
            "QUALIFY expiry = min(expiry) OVER (PARTITION BY segment, name, instrument_type = 'FUT')",
            [str(files.folder / INSTRUMENTS_FILE), files.day, underlyings],
        ).fetchall()
        return InstrumentLookup._with_brokers(cur, files, rows)

    @staticmethod
    def _with_brokers(
        cur: Any, files: Files, rows: list[tuple], brokers: tuple[str, ...] | None = None
    ) -> dict[str, Instrument]:
        rows.sort(key=lambda row: row[0])
        instruments = {row[1]: Instrument(*row[1:]) for row in rows}
        brokers = files.brokers if brokers is None else brokers
        if not instruments or not brokers:
            return instruments
        paths = {str(files.folder / symbols_file(broker)): broker for broker in brokers}
        order = {broker: index for index, broker in enumerate(files.brokers)}
        where, params = _key_filter(list(instruments))
        rows = cur.execute(
            f"SELECT filename, file_row_number, key, {', '.join(MAPPING_COLUMNS)} "
            "FROM read_parquet(?, filename = true, file_row_number = true, union_by_name = true) "
            f"WHERE {where}",
            [list(paths), *params],
        ).fetchall()
        rows.sort(key=lambda row: (order[paths[row[0]]], row[1]))
        for filename, _, key, *values in rows:
            instruments[key].brokers[paths[filename]] = BrokerSymbol(*values)
        return instruments

    @staticmethod
    def _candidates(
        cur: Any, files: Files, broker: str, tokens: list[str], symbols: list[str]
    ) -> list[Candidate]:
        mapping = ", ".join(f"s.{c}" for c in MAPPING_COLUMNS)
        rows = cur.execute(
            "WITH s AS (SELECT file_row_number AS n, * FROM read_parquet(?, file_row_number = true)), "
            "hit AS (SELECT DISTINCT key FROM s "
            "WHERE trim(CAST(token AS VARCHAR), ?) IN (SELECT unnest(?::VARCHAR[])) "
            "OR upper(trim(symbol, ?)) IN (SELECT unnest(?::VARCHAR[])) "
            "OR strlen(symbol) <> length(symbol)), "
            "pos AS (SELECT key, min(file_row_number) AS position "
            "FROM read_parquet(?, file_row_number = true) WHERE key IN (SELECT key FROM hit) GROUP BY key) "
            f"SELECT pos.position, s.n, s.key, {mapping} FROM s JOIN pos ON s.key = pos.key",
            [
                str(files.folder / symbols_file(broker)),
                WHITESPACE,
                tokens,
                WHITESPACE,
                symbols,
                str(files.folder / INSTRUMENTS_FILE),
            ],
        ).fetchall()
        latest: dict[str, tuple] = {}
        for row in rows:
            current = latest.get(row[2])
            if current is None or row[1] > current[1]:
                latest[row[2]] = row
        ordered = sorted(latest.values(), key=lambda row: row[0])
        return [Candidate(row[0], row[2], BrokerSymbol(*row[3:])) for row in ordered]
