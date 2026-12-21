from __future__ import annotations

import functools
import inspect
import threading
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any

from core.marketdata.history import KINDS, SERIES_RANKS, day_bounds_ms, day_start_ms, ist_day
from core.marketdata.ticks import CALENDAR_SEGMENT
from core.scheduling.market_calendar import IST, MCX_FO

from .daily import DAILY_SCHEMA, DailyStore

DATABASE = "candles.duckdb"
THROUGH_SEGMENTS = ("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO", "DELTA_FO")
TEMP_DIR = "tmp"
PRICE = "DECIMAL(12,2)"
CSV_TYPES = (
    "{'key': 'VARCHAR', 'minute': 'BIGINT', 'open': 'BIGINT', 'high': 'BIGINT', 'low': 'BIGINT', "
    "'close': 'BIGINT', 'volume': 'BIGINT', 'oi': 'BIGINT', 'source': 'VARCHAR'}"
)

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS candles (key VARCHAR NOT NULL, minute TIMESTAMPTZ NOT NULL, "
    f"open {PRICE} NOT NULL, high {PRICE} NOT NULL, low {PRICE} NOT NULL, close {PRICE} NOT NULL, "
    "volume BIGINT NOT NULL, oi BIGINT, source VARCHAR)",
    "CREATE TABLE IF NOT EXISTS instruments (key VARCHAR PRIMARY KEY, segment VARCHAR, kind VARCHAR, "
    "symbol VARCHAR, name VARCHAR, instrument_type VARCHAR, expiry DATE, strike DECIMAL(14,2), "
    "lot_size INTEGER, wanted BOOLEAN, start_day DATE, end_day DATE, rows BIGINT, first_minute TIMESTAMPTZ, "
    "last_minute TIMESTAMPTZ, source VARCHAR, updated_at TIMESTAMPTZ)",
    "CREATE TABLE IF NOT EXISTS future_contracts (segment VARCHAR, name VARCHAR, expiry DATE, key VARCHAR, "
    "symbol VARCHAR, lot_size INTEGER, first_day DATE, last_day DATE, rows BIGINT, archived_at TIMESTAMPTZ, "
    "PRIMARY KEY (segment, name, expiry))",
    "CREATE TABLE IF NOT EXISTS future_candles (segment VARCHAR NOT NULL, name VARCHAR NOT NULL, "
    f"expiry DATE NOT NULL, minute TIMESTAMPTZ NOT NULL, open {PRICE} NOT NULL, high {PRICE} NOT NULL, "
    f"low {PRICE} NOT NULL, close {PRICE} NOT NULL, volume BIGINT NOT NULL, oi BIGINT, source VARCHAR)",
    "CREATE TABLE IF NOT EXISTS future_series (segment VARCHAR, name VARCHAR, since DATE, "
    "PRIMARY KEY (segment, name))",
    "CREATE TABLE IF NOT EXISTS greeks (key VARCHAR NOT NULL, minute TIMESTAMPTZ NOT NULL, iv DOUBLE, "
    "delta DOUBLE, gamma DOUBLE, theta DOUBLE, vega DOUBLE, forward DOUBLE, tte DOUBLE, model UTINYINT, "
    "source UTINYINT)",
    "CREATE TABLE IF NOT EXISTS greek_days (segment VARCHAR, name VARCHAR, day DATE, rows BIGINT, "
    "computed_at TIMESTAMPTZ, PRIMARY KEY (segment, name, day))",
    "CREATE TABLE IF NOT EXISTS greek_underlyings (segment VARCHAR, name VARCHAR, spot VARCHAR, version BIGINT, "
    "PRIMARY KEY (segment, name))",
    "CREATE TABLE IF NOT EXISTS greek_units (id VARCHAR PRIMARY KEY, segment VARCHAR, name VARCHAR, "
    "start_day DATE, end_day DATE, version BIGINT, issued_at TIMESTAMPTZ)",
    "CREATE TABLE IF NOT EXISTS straddles (segment VARCHAR NOT NULL, name VARCHAR NOT NULL, expiry DATE NOT NULL, "
    "minute TIMESTAMPTZ NOT NULL, strike DOUBLE, price DOUBLE, volume DOUBLE, oi DOUBLE, iv DOUBLE)",
    "CREATE TABLE IF NOT EXISTS store_meta (key VARCHAR PRIMARY KEY, value VARCHAR)",
    "ALTER TABLE instruments ADD COLUMN IF NOT EXISTS expiry_at TIMESTAMPTZ",
    "ALTER TABLE instruments ADD COLUMN IF NOT EXISTS contract_value DOUBLE",
    "ALTER TABLE straddles ADD COLUMN IF NOT EXISTS open DOUBLE",
    "ALTER TABLE straddles ADD COLUMN IF NOT EXISTS high DOUBLE",
    "ALTER TABLE straddles ADD COLUMN IF NOT EXISTS low DOUBLE",
    "ALTER TABLE straddles ADD COLUMN IF NOT EXISTS synthetic_open DOUBLE",
    "ALTER TABLE straddles ADD COLUMN IF NOT EXISTS synthetic_close DOUBLE",
    "CREATE TABLE IF NOT EXISTS refills (key VARCHAR NOT NULL, day DATE NOT NULL, tries INTEGER NOT NULL, "
    "tried_at TIMESTAMPTZ, PRIMARY KEY (key, day))",
    *DAILY_SCHEMA,
)
GREEKS_REVISION = "4"
MAX_REFILLS = 2
CANDLE_FIELDS = (
    "epoch_ms(minute), CAST(open * 100 AS BIGINT), CAST(high * 100 AS BIGINT), CAST(low * 100 AS BIGINT), "
    "CAST(close * 100 AS BIGINT), volume, oi, source"
)
CLOSE_DAYS = 15
DAY_MS = 86_400_000
GREEK_CSV_TYPES = (
    "{'key': 'VARCHAR', 'minute': 'BIGINT', 'iv': 'DOUBLE', 'delta': 'DOUBLE', 'gamma': 'DOUBLE', "
    "'theta': 'DOUBLE', 'vega': 'DOUBLE', 'forward': 'DOUBLE', 'tte': 'DOUBLE', 'model': 'UTINYINT', "
    "'source': 'UTINYINT'}"
)
GREEK_FIELDS = "epoch_ms(minute), iv, delta, gamma, theta, vega, forward, tte, model, source"
STRADDLE_CSV_TYPES = (
    "{'segment': 'VARCHAR', 'name': 'VARCHAR', 'expiry': 'DATE', 'minute': 'BIGINT', 'strike': 'DOUBLE', "
    "'price': 'DOUBLE', 'volume': 'DOUBLE', 'oi': 'DOUBLE', 'iv': 'DOUBLE', 'open': 'DOUBLE', "
    "'high': 'DOUBLE', 'low': 'DOUBLE', 'synthetic_open': 'DOUBLE', 'synthetic_close': 'DOUBLE'}"
)
STRADDLE_VALUES = (
    "strike",
    "price",
    "volume",
    "oi",
    "iv",
    "open",
    "high",
    "low",
    "synthetic_open",
    "synthetic_close",
)


def straddle_csv_columns(path: Path) -> tuple[str, str]:
    with open(path, encoding="utf-8") as handle:
        header = [name.strip() for name in handle.readline().split(",")]
    known = {"segment": "VARCHAR", "name": "VARCHAR", "expiry": "DATE", "minute": "BIGINT"}
    if not {"expiry", "minute", "price"} <= set(header):
        raise ChunkError("The straddles file has no expiry, minute or price column.")
    allowed = set(known) | set(STRADDLE_VALUES)
    if len(set(header)) != len(header) or not set(header) <= allowed:
        raise ChunkError("The straddles file has a column the history store doesn't know, or one twice.")
    types = ", ".join(f"'{name}': '{known.get(name, 'DOUBLE')}'" for name in header)
    values = ", ".join(f"s.{name}" if name in header else "NULL" for name in STRADDLE_VALUES)
    return "{" + types + "}", values


STRADDLE_FIELDS = (
    "epoch_ms(minute), strike, price, volume, oi, iv, open, high, low, synthetic_open, synthetic_close"
)
UNIT_DAYS = 31
UNIT_KEEP = timedelta(days=2)
EPOCH = date(1970, 1, 1)
IST_OFFSET_MS = 19_800_000
INSTRUMENT_FIELDS = (
    "key, symbol, name, kind, instrument_type, expiry, strike, wanted, start_day, end_day, rows, "
    "epoch_ms(first_minute), epoch_ms(last_minute), source"
)


class ChunkError(ValueError):
    pass


@dataclass(frozen=True)
class Meta:
    key: str
    segment: str
    kind: str
    symbol: str
    name: str
    instrument_type: str
    expiry: date | None
    strike: Decimal | None
    lot_size: int
    expiry_ms: int | None = None
    contract_value: float | None = None


@dataclass(frozen=True)
class StoredInstrument:
    key: str
    symbol: str | None
    expiry: date | None
    wanted: bool
    start_day: date | None
    end_day: date | None
    kind: str | None = None


@dataclass(frozen=True)
class SeriesContract:
    expiry: date
    key: str | None
    symbol: str | None
    archived: bool
    start_day: date | None
    end_day: date | None
    rows: int
    last: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "expiry": self.expiry.isoformat(),
            "key": self.key,
            "symbol": self.symbol,
            "archived": self.archived,
            "start_day": _iso(self.start_day),
            "end_day": _iso(self.end_day),
            "rows": self.rows,
        }


@dataclass(frozen=True)
class ChunkItem:
    key: str
    start: date
    end: date
    rows: int
    source: str


@dataclass(frozen=True)
class GreekUnit:
    id: str
    segment: str
    name: str
    start: date
    end: date
    version: int = 0

    @property
    def input_name(self) -> str:
        return f"greeks-in-{self.id}.parquet"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "segment": self.segment,
            "name": self.name,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "file": self.input_name,
        }


def dirty_ranges(first: date, last: date, done: set[date], cap: int = UNIT_DAYS) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    day = last
    end: date | None = None
    while day >= first:
        if day in done:
            if end is not None:
                out.append((day + timedelta(days=1), end))
                end = None
        else:
            if end is None:
                end = day
            elif (end - day).days + 1 > cap:
                out.append((day + timedelta(days=1), end))
                end = day
        day -= timedelta(days=1)
    if end is not None:
        out.append((first, end))
    return out


def series_symbol(name: str, rank: int) -> str:
    return f"{name}-{'I' * rank}"


def rank_ranges(
    expiries: Iterable[date], rank: int, first: date, last: date
) -> list[tuple[date, date, date]]:
    ordered = sorted(set(expiries))
    out: list[tuple[date, date, date]] = []
    day = first
    while day <= last:
        index = bisect_left(ordered, day)
        if index + rank - 1 >= len(ordered):
            break
        end = min(ordered[index], last)
        out.append((day, end, ordered[index + rank - 1]))
        day = end + timedelta(days=1)
    return out


def covered(
    start: date | None, end: date | None, spans: Iterable[tuple[date, date]]
) -> tuple[date | None, date | None]:
    blocks: list[list[date]] = []
    for lo, hi in sorted(spans):
        if blocks and lo <= blocks[-1][1] + timedelta(days=1):
            blocks[-1][1] = max(blocks[-1][1], hi)
        else:
            blocks.append([lo, hi])
    if not blocks:
        return start, end
    if start is None or end is None:
        start, end = blocks[-1]
    grown = True
    while grown:
        grown = False
        for lo, hi in blocks:
            if lo <= end + timedelta(days=1) and hi >= start - timedelta(days=1) and (lo < start or hi > end):
                start, end, grown = min(start, lo), max(end, hi), True
    return start, end


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _candle(row: tuple) -> dict[str, Any]:
    minute, o, h, lo, c, volume, oi, source = row
    return {
        "minute": int(minute),
        "open": o / 100,
        "high": h / 100,
        "low": lo / 100,
        "close": c / 100,
        "volume": int(volume),
        "oi": None if oi is None else int(oi),
        "source": source,
        "live": False,
    }


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


class _Use:
    __slots__ = ("store",)

    def __init__(self, store: HistoryStore):
        self.store = store

    def __enter__(self) -> HistoryStore:
        store = self.store
        with store._guard:
            store._users += 1
        try:
            store.open()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return store

    def __exit__(self, *_exc) -> None:
        store = self.store
        with store._guard:
            store._users -= 1
            store.used_at = monotonic()


class HistoryStore(DailyStore):
    def __init__(self, folder: Path, memory_limit: str = "1GB", threads: int = 2):
        self.folder = Path(folder)
        self.path = self.folder / DATABASE
        self.memory_limit = memory_limit
        self.threads = threads
        self.lock = threading.Lock()
        self._con = None
        self._opening = threading.Lock()
        self._guard = threading.Lock()
        self._users = 0
        self.used_at = monotonic()
        self.generation = 0

    @property
    def is_open(self) -> bool:
        return self._con is not None

    @property
    def in_use(self) -> bool:
        return self._users > 0

    def using(self) -> _Use:
        return _Use(self)

    def close_if_idle(self, idle: float) -> bool:
        with self._guard:
            con = self._con
            if con is None or self._users or monotonic() - self.used_at < idle:
                return False
            self._con = None
            con.close()
            return True

    def open(self) -> HistoryStore:
        with self._opening:
            if self._con is None:
                self._open()
        return self

    def _open(self) -> None:
        import duckdb

        temp = self.folder / TEMP_DIR
        temp.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(
            str(self.path),
            config={
                "memory_limit": self.memory_limit,
                "threads": max(1, self.threads),
                "temp_directory": str(temp),
            },
        )
        try:
            con.execute("SET GLOBAL TimeZone = 'Asia/Kolkata'")
        except duckdb.Error:
            pass
        for statement in SCHEMA:
            con.execute(statement)
        self._con = con
        self._greeks_revision()

    def _greeks_revision(self) -> None:
        con = self._con
        row = con.execute("SELECT value FROM store_meta WHERE key = 'greeks_revision'").fetchone()
        if row is not None and row[0] == GREEKS_REVISION:
            return
        self.generation += 1
        con.execute("BEGIN")
        try:
            con.execute("DELETE FROM greek_days")
            con.execute("UPDATE greek_underlyings SET version = coalesce(version, 0) + 1")
            con.execute(
                "INSERT INTO store_meta VALUES ('greeks_revision', ?) ON CONFLICT (key) DO UPDATE "
                "SET value = excluded.value",
                [GREEKS_REVISION],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self.lock:
            if self._con is not None:
                self._con.close()
                self._con = None

    def _reader(self):
        if self._con is None:
            raise RuntimeError("The history store isn't open.")
        return self._con.cursor()

    def _writer(self):
        if self._con is None:
            raise RuntimeError("The history store isn't open.")
        self.generation += 1
        return self._con

    def size_bytes(self) -> int:
        total = 0
        for path in (self.path, self.path.with_name(self.path.name + ".wal")):
            try:
                total += path.stat().st_size
            except OSError:
                continue
        return total

    def stored(self, keys: Sequence[str] | None = None) -> dict[str, StoredInstrument]:
        query = "SELECT key, symbol, expiry, wanted, start_day, end_day, kind FROM instruments"
        if keys is None:
            rows = self._reader().execute(query).fetchall()
        else:
            rows = (
                self._reader()
                .execute(f"{query} WHERE key IN (SELECT unnest(?::VARCHAR[]))", [list(keys)])
                .fetchall()
            )
        return {
            key: StoredInstrument(key, symbol, expiry, bool(wanted), start, end, kind)
            for key, symbol, expiry, wanted, start, end, kind in rows
        }

    def _changed_metas(self, unique: Sequence[Meta]) -> tuple[list[Meta], bool]:
        current = {
            row[0]: row[1:]
            for row in self._reader()
            .execute(
                "SELECT key, segment, kind, symbol, name, instrument_type, expiry, strike, lot_size, "
                "epoch_ms(expiry_at), wanted FROM instruments"
            )
            .fetchall()
        }
        changed = [
            m
            for m in unique
            if current.get(m.key)
            != (
                m.segment,
                m.kind,
                m.symbol,
                m.name,
                m.instrument_type,
                m.expiry,
                m.strike,
                int(m.lot_size or 0),
                m.expiry_ms,
                True,
            )
        ]
        keys = {m.key for m in unique}
        return changed, any(row[-1] and key not in keys for key, row in current.items())

    def upsert(self, metas: Sequence[Meta]) -> None:
        every = list({m.key: m for m in metas}.values())
        unique, unwanted = self._changed_metas(every)
        if not unique and not unwanted:
            return
        columns = [
            [m.key for m in unique],
            [m.segment for m in unique],
            [m.kind for m in unique],
            [m.symbol for m in unique],
            [m.name for m in unique],
            [m.instrument_type for m in unique],
            [m.expiry for m in unique],
            [m.strike for m in unique],
            [int(m.lot_size or 0) for m in unique],
            [m.expiry_ms for m in unique],
            [m.contract_value for m in unique],
        ]
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                if unique:
                    con.execute(
                        "INSERT INTO instruments (key, segment, kind, symbol, name, instrument_type, expiry, "
                        "strike, lot_size, expiry_at, contract_value, wanted, rows, updated_at) "
                        "SELECT key, segment, kind, symbol, name, itype, expiry, strike, lot_size, "
                        "CASE WHEN at_ms IS NULL THEN NULL ELSE to_timestamp(at_ms / 1000) END, "
                        "contract_value, true, 0, now() "
                        "FROM (SELECT unnest(?::VARCHAR[]) AS key, unnest(?::VARCHAR[]) AS segment, "
                        "unnest(?::VARCHAR[]) AS kind, unnest(?::VARCHAR[]) AS symbol, unnest(?::VARCHAR[]) AS name, "
                        "unnest(?::VARCHAR[]) AS itype, unnest(?::DATE[]) AS expiry, "
                        "unnest(?::DECIMAL(14,2)[]) AS strike, unnest(?::INTEGER[]) AS lot_size, "
                        "unnest(?::BIGINT[]) AS at_ms, unnest(?::DOUBLE[]) AS contract_value) "
                        "ON CONFLICT (key) DO UPDATE SET segment = excluded.segment, kind = excluded.kind, "
                        "symbol = excluded.symbol, name = excluded.name, "
                        "instrument_type = excluded.instrument_type, expiry = excluded.expiry, "
                        "strike = excluded.strike, lot_size = excluded.lot_size, expiry_at = excluded.expiry_at, "
                        "contract_value = excluded.contract_value, wanted = true",
                        columns,
                    )
                if unwanted:
                    con.execute(
                        "UPDATE instruments SET wanted = false WHERE wanted AND key NOT IN (SELECT unnest(?::VARCHAR[]))",
                        [[m.key for m in every]],
                    )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise

    def delete(self, keys: Iterable[str]) -> tuple[int, int]:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return 0, 0
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                candles = con.execute(
                    "DELETE FROM candles WHERE key IN (SELECT unnest(?::VARCHAR[]))", [wanted]
                ).fetchone()[0]
                con.execute("DELETE FROM greeks WHERE key IN (SELECT unnest(?::VARCHAR[]))", [wanted])
                instruments = con.execute(
                    "DELETE FROM instruments WHERE key IN (SELECT unnest(?::VARCHAR[]))", [wanted]
                ).fetchone()[0]
                self._delete_daily(con, wanted)
                self._drop_orphan_straddles(con)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return int(instruments), int(candles)

    @staticmethod
    def _drop_orphan_straddles(con) -> None:
        con.execute(
            "DELETE FROM straddles s WHERE NOT EXISTS (SELECT 1 FROM instruments i WHERE i.kind = 'option' "
            "AND i.segment = s.segment AND i.name = s.name AND i.expiry = s.expiry)"
        )

    def unwanted_keys(self) -> list[str]:
        return [
            row[0]
            for row in self._reader().execute("SELECT key FROM instruments WHERE NOT wanted").fetchall()
        ]

    def delete_unwanted(self) -> tuple[int, int]:
        return self.delete(self.unwanted_keys())

    def ingest(self, path: Path | None, items: Sequence[ChunkItem]) -> int:
        if not items:
            return 0
        per_key: dict[str, list[ChunkItem]] = {}
        for item in items:
            if item.start > item.end:
                raise ChunkError(f"{item.key}: the range starts after it ends.")
            per_key.setdefault(item.key, []).append(item)
        bounds = [(item.key, *day_bounds_ms(item.start, item.end)) for item in items]
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                known: dict[str, tuple[date | None, date | None, date | None, date | None]] = {}
                for key, start, end, refill, first, last in con.execute(
                    "SELECT i.key, i.start_day, i.end_day, max(r.day), "
                    "CAST(timezone('Asia/Kolkata', i.first_minute) AS DATE), "
                    "CAST(timezone('Asia/Kolkata', i.last_minute) AS DATE) FROM instruments i "
                    "LEFT JOIN refills r ON r.key = i.key "
                    "WHERE i.key IN (SELECT unnest(?::VARCHAR[])) GROUP BY ALL",
                    [list(per_key)],
                ).fetchall():
                    lows = [d for d in (start, first) if d is not None]
                    highs = [d for d in (end, refill, last) if d is not None]
                    known[key] = (start, end, min(lows, default=None), max(highs, default=None))
                ranges = [b for b in bounds if b[0] in known]
                if path is not None and ranges:
                    con.execute(
                        "CREATE OR REPLACE TEMP TABLE chunk AS SELECT DISTINCT ON (c.key, c.minute) c.* "
                        f"FROM read_csv(?, header = true, columns = {CSV_TYPES}) c "
                        "SEMI JOIN (SELECT unnest(?::VARCHAR[]) AS key, unnest(?::BIGINT[]) AS lo, "
                        "unnest(?::BIGINT[]) AS hi) r ON c.key = r.key AND c.minute BETWEEN r.lo AND r.hi",
                        [str(path), [r[0] for r in ranges], [r[1] for r in ranges], [r[2] for r in ranges]],
                    )
                else:
                    con.execute(
                        "CREATE OR REPLACE TEMP TABLE chunk (key VARCHAR, minute BIGINT, open BIGINT, "
                        "high BIGINT, low BIGINT, close BIGINT, volume BIGINT, oi BIGINT, source VARCHAR)"
                    )
                redo = [
                    r
                    for r in ranges
                    if known[r[0]][2] is not None
                    and known[r[0]][3] is not None
                    and r[1] <= day_bounds_ms(known[r[0]][3], known[r[0]][3])[1]
                    and r[2] >= day_start_ms(known[r[0]][2])
                ]
                touched: set[str] = set()
                for key, lo, hi in redo:
                    deleted = con.execute(
                        "DELETE FROM candles WHERE key = ? AND minute >= to_timestamp(? / 1000) "
                        "AND minute <= to_timestamp(? / 1000)",
                        [key, lo, hi],
                    ).fetchone()[0]
                    if deleted:
                        touched.add(key)
                inserted = con.execute(
                    "INSERT INTO candles SELECT key, to_timestamp(minute / 1000), "
                    f"CAST(open * 0.01 AS {PRICE}), CAST(high * 0.01 AS {PRICE}), CAST(low * 0.01 AS {PRICE}), "
                    f"CAST(close * 0.01 AS {PRICE}), coalesce(volume, 0), oi, source FROM chunk "
                    "WHERE open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL "
                    "ORDER BY key, minute"
                ).fetchone()[0]
                stats = {
                    key: (count, first, last)
                    for key, count, first, last in con.execute(
                        "SELECT key, count(*), min(minute), max(minute) FROM chunk "
                        "WHERE open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL "
                        "GROUP BY key"
                    ).fetchall()
                }
                keys = [k for k in per_key if k in known]
                spans = {
                    k: covered(known[k][0], known[k][1], [(i.start, i.end) for i in per_key[k]]) for k in keys
                }
                if keys:
                    con.execute(
                        "UPDATE instruments SET start_day = u.lo, end_day = u.hi, "
                        "rows = coalesce(instruments.rows, 0) + u.n, "
                        "first_minute = least(instruments.first_minute, to_timestamp(u.first / 1000)), "
                        "last_minute = greatest(instruments.last_minute, to_timestamp(u.last / 1000)), "
                        "source = coalesce(u.src, instruments.source), updated_at = now() "
                        "FROM (SELECT unnest(?::VARCHAR[]) AS key, unnest(?::DATE[]) AS lo, "
                        "unnest(?::DATE[]) AS hi, unnest(?::BIGINT[]) AS n, unnest(?::BIGINT[]) AS first, "
                        "unnest(?::BIGINT[]) AS last, unnest(?::VARCHAR[]) AS src) u "
                        "WHERE instruments.key = u.key",
                        [
                            keys,
                            [spans[k][0] for k in keys],
                            [spans[k][1] for k in keys],
                            [stats.get(k, (0, None, None))[0] for k in keys],
                            [stats.get(k, (0, None, None))[1] for k in keys],
                            [stats.get(k, (0, None, None))[2] for k in keys],
                            [per_key[k][-1].source or None for k in keys],
                        ],
                    )
                if touched:
                    con.execute(
                        "UPDATE instruments SET rows = s.n, first_minute = s.first, last_minute = s.last "
                        "FROM (SELECT t.key, count(c.minute) AS n, min(c.minute) AS first, max(c.minute) AS last "
                        "FROM (SELECT unnest(?::VARCHAR[]) AS key) t LEFT JOIN candles c ON c.key = t.key "
                        "GROUP BY t.key) s "
                        "WHERE instruments.key = s.key",
                        [sorted(touched)],
                    )
                days = con.execute(
                    f"SELECT DISTINCT key, (minute + {IST_OFFSET_MS}) // 86400000 FROM chunk "
                    "WHERE open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL"
                ).fetchall()
                self._mark_dirty(
                    con,
                    [(k, i.start, i.end) for k in keys if k in touched for i in per_key[k]]
                    + [
                        (k, EPOCH + timedelta(days=int(n)), EPOCH + timedelta(days=int(n)))
                        for k, n in days
                        if k not in touched
                    ],
                )
                con.execute("DROP TABLE chunk")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return int(inserted)

    def instrument(self, key: str) -> dict[str, Any] | None:
        row = (
            self._reader()
            .execute(f"SELECT {INSTRUMENT_FIELDS} FROM instruments WHERE key = ?", [key])
            .fetchone()
        )
        return self._instrument_out(row) if row else None

    @staticmethod
    def _instrument_out(row: tuple) -> dict[str, Any]:
        (key, symbol, name, kind, itype, expiry, strike, wanted, start, end, rows, first, last, source) = row
        return {
            "key": key,
            "symbol": symbol,
            "name": name,
            "kind": kind,
            "instrument_type": itype,
            "expiry": _iso(expiry),
            "strike": _number(strike),
            "wanted": bool(wanted),
            "start_day": _iso(start),
            "end_day": _iso(end),
            "rows": int(rows or 0),
            "first": first,
            "last": last,
            "source": source,
        }

    def candles(
        self, key: str, start: int | None = None, end: int | None = None, limit: int = 1000
    ) -> list[dict[str, Any]]:
        where, params = ["key = ?"], [key]
        if start is not None:
            where.append("minute >= to_timestamp(? / 1000)")
            params.append(start)
        if end is not None:
            where.append("minute <= to_timestamp(? / 1000)")
            params.append(end)
        rows = (
            self._reader()
            .execute(
                f"SELECT {CANDLE_FIELDS} FROM candles WHERE {' AND '.join(where)} ORDER BY minute DESC LIMIT ?",
                [*params, max(1, limit)],
            )
            .fetchall()
        )
        return [_candle(row) for row in reversed(rows)]

    def closes_before(self, keys: Sequence[str], end: int, days: int = CLOSE_DAYS) -> dict[str, float]:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return {}
        cur = self._reader()
        select = (
            "SELECT key, arg_max(CAST(close * 100 AS BIGINT), minute) FROM candles "
            "WHERE key IN (SELECT unnest(?::VARCHAR[])) AND minute <= to_timestamp(? / 1000)"
        )
        found = dict(
            cur.execute(
                f"{select} AND minute >= to_timestamp(? / 1000) GROUP BY key", [wanted, end, end - days * DAY_MS]
            ).fetchall()
        )
        missing = [k for k in wanted if k not in found]
        if missing:
            found.update(cur.execute(f"{select} GROUP BY key", [missing, end]).fetchall())
        return {key: found[key] / 100 for key in wanted if key in found}

    def instruments_of(self, keys: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not keys:
            return {}
        rows = (
            self._reader()
            .execute(
                f"SELECT {INSTRUMENT_FIELDS} FROM instruments WHERE key IN ({', '.join('?' * len(keys))})",
                list(keys),
            )
            .fetchall()
        )
        return {row[0]: self._instrument_out(row) for row in rows}

    def read_candles(
        self,
        keys: Sequence[str],
        start: int | None,
        end: int | None,
        limit: int,
        newest: bool = False,
        after: tuple[str, int] | None = None,
    ) -> list[tuple]:
        if not keys:
            return []
        where, params = [f"key IN ({', '.join('?' * len(keys))})"], list(keys)
        if start is not None:
            where.append("minute >= to_timestamp(? / 1000)")
            params.append(start)
        if end is not None:
            where.append("minute <= to_timestamp(? / 1000)")
            params.append(end)
        if after is not None:
            where.append("(key > ? OR (key = ? AND minute > to_timestamp(? / 1000)))")
            params += [after[0], after[0], after[1]]
        fields = f"SELECT key, {CANDLE_FIELDS} FROM candles WHERE {' AND '.join(where)}"
        if newest:
            sql = (
                f"{fields} QUALIFY row_number() OVER (PARTITION BY key ORDER BY minute DESC) <= ? "
                "ORDER BY key, minute"
            )
        else:
            sql = f"{fields} ORDER BY key, minute LIMIT ?"
        return self._reader().execute(sql, [*params, max(1, limit)]).fetchall()

    def read_greeks(self, keys: Sequence[str], start: int, end: int) -> list[tuple]:
        if not keys:
            return []
        return (
            self._reader()
            .execute(
                f"SELECT key, {GREEK_FIELDS} FROM greeks WHERE key IN ({', '.join('?' * len(keys))}) "
                "AND minute >= to_timestamp(? / 1000) AND minute <= to_timestamp(? / 1000)",
                [*keys, start, end],
            )
            .fetchall()
        )

    def summary(self) -> dict[str, Any]:
        cur = self._reader()
        found = {
            kind: (wanted, stored, rows, first, last)
            for kind, wanted, stored, rows, first, last in cur.execute(
                "SELECT kind, count(*) FILTER (WHERE wanted), count(*) FILTER (WHERE start_day IS NOT NULL), "
                "coalesce(sum(rows), 0), min(start_day), max(end_day) FROM instruments GROUP BY kind"
            ).fetchall()
        }
        total, unwanted = cur.execute(
            "SELECT count(*), count(*) FILTER (WHERE NOT wanted) FROM instruments"
        ).fetchone()
        continuous = cur.execute("SELECT count(*) FROM future_series WHERE since IS NOT NULL").fetchone()[0]
        kinds = []
        for kind in (*KINDS, *sorted(k for k in found if k not in KINDS)):
            wanted, stored, rows, first, last = found.get(kind, (0, 0, 0, None, None))
            kinds.append(
                {
                    "kind": kind,
                    "wanted": int(wanted),
                    "stored": int(stored),
                    "rows": int(rows),
                    "first": _iso(first),
                    "last": _iso(last),
                }
            )
        return {
            "instruments": int(total),
            "rows": sum(k["rows"] for k in kinds),
            "size_bytes": self.size_bytes(),
            "kinds": kinds,
            "unwanted": int(unwanted),
            "continuous": int(continuous),
            "daily": self.daily_summary(),
        }

    def through(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {s: None for s in THROUGH_SEGMENTS}
        rows = (
            self._reader()
            .execute(
                "SELECT split_part(key, ':', 1), min(end_day) FROM instruments "
                "WHERE wanted AND end_day IS NOT NULL GROUP BY 1"
            )
            .fetchall()
        )
        oldest: dict[str, date] = {}
        for prefix, day in rows:
            segment = CALENDAR_SEGMENT.get(prefix)
            if segment is not None and (segment not in oldest or day < oldest[segment]):
                oldest[segment] = day
        for segment, day in oldest.items():
            out[segment] = day.isoformat()
        return out

    def waiting(self) -> dict[str, int]:
        out = {s: 0 for s in THROUGH_SEGMENTS}
        rows = (
            self._reader()
            .execute(
                "SELECT split_part(key, ':', 1), count(*) FROM instruments "
                "WHERE wanted AND end_day IS NULL GROUP BY 1"
            )
            .fetchall()
        )
        for prefix, count in rows:
            segment = CALENDAR_SEGMENT.get(prefix)
            if segment is not None:
                out[segment] += int(count)
        return out

    def list_instruments(
        self,
        kind: str | None = None,
        q: str | None = None,
        wanted: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        where, params = ["true"], []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if wanted is not None:
            where.append("wanted = ?")
            params.append(wanted)
        for word in (q or "").split():
            where.append("(key ILIKE ? OR symbol ILIKE ? OR name ILIKE ?)")
            pattern = f"%{word.replace('%', '').replace('_', '')}%"
            params += [pattern, pattern, pattern]
        clause = " AND ".join(where)
        cur = self._reader()
        total = cur.execute(f"SELECT count(*) FROM instruments WHERE {clause}", params).fetchone()[0]
        rows = cur.execute(
            f"SELECT {INSTRUMENT_FIELDS} FROM instruments WHERE {clause} "
            "ORDER BY wanted DESC, CASE kind WHEN 'spot' THEN 0 WHEN 'equity' THEN 1 WHEN 'future' THEN 2 "
            "ELSE 3 END, name, expiry NULLS FIRST, strike NULLS FIRST, instrument_type, key LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        daily = self._daily_of(cur, [row[0] for row in rows])
        return int(total), [{**self._instrument_out(row), "daily": daily.get(row[0])} for row in rows]

    def archive(self, keys: Iterable[str]) -> tuple[int, int]:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return 0, 0
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                con.execute(
                    "CREATE OR REPLACE TEMP TABLE moving AS SELECT DISTINCT ON (segment, name, expiry) key, segment, "
                    "name, expiry, symbol, lot_size, start_day, end_day FROM instruments "
                    "WHERE key IN (SELECT unnest(?::VARCHAR[])) AND kind = 'future' AND expiry IS NOT NULL "
                    "AND start_day IS NOT NULL ORDER BY segment, name, expiry, rows DESC, key",
                    [wanted],
                )
                con.execute(
                    "DELETE FROM future_candles f WHERE EXISTS (SELECT 1 FROM moving m WHERE m.segment = f.segment "
                    "AND m.name = f.name AND m.expiry = f.expiry)"
                )
                rows = con.execute(
                    "INSERT INTO future_candles SELECT m.segment, m.name, m.expiry, c.minute, c.open, c.high, "
                    "c.low, c.close, c.volume, c.oi, c.source FROM candles c JOIN moving m ON c.key = m.key "
                    "ORDER BY m.segment, m.name, m.expiry, c.minute"
                ).fetchone()[0]
                contracts = con.execute(
                    "INSERT INTO future_contracts SELECT m.segment, m.name, m.expiry, m.key, m.symbol, m.lot_size, "
                    "m.start_day, m.end_day, coalesce(s.n, 0), now() FROM moving m LEFT JOIN "
                    "(SELECT f.segment, f.name, f.expiry, count(*) AS n FROM future_candles f SEMI JOIN moving x "
                    "ON x.segment = f.segment AND x.name = f.name AND x.expiry = f.expiry GROUP BY ALL) s "
                    "ON s.segment = m.segment AND s.name = m.name AND s.expiry = m.expiry "
                    "ON CONFLICT (segment, name, expiry) DO UPDATE SET key = excluded.key, symbol = excluded.symbol, "
                    "lot_size = excluded.lot_size, first_day = excluded.first_day, last_day = excluded.last_day, "
                    "rows = excluded.rows, archived_at = excluded.archived_at"
                ).fetchone()[0]
                con.execute("DELETE FROM candles WHERE key IN (SELECT unnest(?::VARCHAR[]))", [wanted])
                con.execute("DELETE FROM instruments WHERE key IN (SELECT unnest(?::VARCHAR[]))", [wanted])
                con.execute("DROP TABLE moving")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return int(contracts), int(rows)

    def track_series(self, day: date, tracked: Mapping[tuple[str, str], Sequence[str]]) -> None:
        if not tracked:
            return
        pairs = sorted(tracked)
        thirds = {
            pair: keys[SERIES_RANKS - 1]
            for pair, keys in tracked.items()
            if pair[0] != MCX_FO and len(keys) >= SERIES_RANKS
        }
        reader = self._reader()
        firsts = dict(
            reader.execute(
                "SELECT key, epoch_ms(first_minute) FROM instruments WHERE key IN (SELECT unnest(?::VARCHAR[])) "
                "AND start_day IS NOT NULL AND rows > 0 AND first_minute IS NOT NULL",
                [sorted(set(thirds.values()))],
            ).fetchall()
        )
        known = {
            (segment, name): since
            for segment, name, since in reader.execute("SELECT segment, name, since FROM future_series").fetchall()
        }
        found = {
            pair: day
            if pair[0] == MCX_FO
            else (ist_day(firsts[thirds[pair]]) if thirds.get(pair) in firsts else None)
            for pair in pairs
        }
        pairs = [p for p in pairs if p not in known or (known[p] is None and found[p] is not None)]
        if not pairs:
            return
        since = [found[p] for p in pairs]
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                con.execute(
                    "INSERT INTO future_series SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::DATE[]) "
                    "ON CONFLICT (segment, name) DO UPDATE SET since = coalesce(since, excluded.since)",
                    [[p[0] for p in pairs], [p[1] for p in pairs], since],
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise

    def _contracts(
        self, cur, pair: tuple[str, str] | None = None
    ) -> dict[tuple[str, str], dict[date, SeriesContract]]:
        where, params = ("segment = ? AND name = ?", list(pair)) if pair else ("true", [])
        out: dict[tuple[str, str], dict[date, SeriesContract]] = {}
        for segment, name, expiry, symbol, first, last, rows in cur.execute(
            "SELECT segment, name, expiry, symbol, first_day, last_day, rows FROM future_contracts "
            f"WHERE {where}",
            params,
        ).fetchall():
            out.setdefault((segment, name), {})[expiry] = SeriesContract(
                expiry, None, symbol, True, first, last, int(rows or 0)
            )
        for segment, name, expiry, key, symbol, first, last, rows, newest in cur.execute(
            "SELECT segment, name, expiry, key, symbol, start_day, end_day, rows, epoch_ms(last_minute) "
            f"FROM instruments WHERE kind = 'future' AND expiry IS NOT NULL AND {where} "
            "ORDER BY coalesce(rows, 0), key",
            params,
        ).fetchall():
            out.setdefault((segment, name), {})[expiry] = SeriesContract(
                expiry, key, symbol, False, first, last, int(rows or 0), newest
            )
        return out

    def series_info(self, segment: str, name: str) -> tuple[date | None, dict[date, SeriesContract]]:
        cur = self._reader()
        row = cur.execute(
            "SELECT since FROM future_series WHERE segment = ? AND name = ?", [segment, name]
        ).fetchone()
        return (row[0] if row else None), self._contracts(cur, (segment, name)).get((segment, name), {})

    def series_list(self) -> list[dict[str, Any]]:
        cur = self._reader()
        series = cur.execute(
            "SELECT segment, name, since FROM future_series ORDER BY segment, name"
        ).fetchall()
        contracts = self._contracts(cur)
        return [
            {
                "segment": segment,
                "underlying": name,
                "since": _iso(since),
                "contracts": [c.to_dict() for _, c in sorted(contracts.get((segment, name), {}).items())],
            }
            for segment, name, since in series
        ]

    def continuous(
        self,
        segment: str,
        name: str,
        rank: int,
        start: int | None = None,
        end: int | None = None,
        limit: int = 1000,
        today: date | None = None,
    ) -> tuple[date | None, dict[date, SeriesContract], list[dict[str, Any]]]:
        since, contracts = self.series_info(segment, name)
        if since is None or not contracts:
            return since, contracts, []
        first = max(since, ist_day(start)) if start is not None else since
        last = ist_day(end) if end is not None else (today or datetime.now(IST).date())
        cur = self._reader()
        remaining = max(1, limit)
        found: list[dict[str, Any]] = []
        for lo_day, hi_day, expiry in reversed(rank_ranges(contracts, rank, first, last)):
            contract = contracts[expiry]
            lo, hi = day_bounds_ms(lo_day, hi_day)
            lo, hi = max(lo, start) if start is not None else lo, min(hi, end) if end is not None else hi
            if lo > hi or not contract.rows:
                continue
            if contract.archived:
                table, where, params = (
                    "future_candles",
                    "segment = ? AND name = ? AND expiry = ?",
                    [segment, name, expiry],
                )
            else:
                table, where, params = "candles", "key = ?", [contract.key]
            rows = cur.execute(
                f"SELECT {CANDLE_FIELDS} FROM {table} WHERE {where} AND minute >= to_timestamp(? / 1000) "
                "AND minute <= to_timestamp(? / 1000) ORDER BY minute DESC LIMIT ?",
                [*params, lo, hi, remaining],
            ).fetchall()
            extra = {"expiry": expiry.isoformat(), "key": contract.key}
            found.extend({**_candle(row), **extra} for row in rows)
            remaining -= len(rows)
            if remaining <= 0:
                break
        found.reverse()
        return since, contracts, found

    @staticmethod
    def _mark_dirty(con, ranges: Sequence[tuple[str, date, date]]) -> None:
        if not ranges:
            return
        con.execute(
            "CREATE OR REPLACE TEMP TABLE touched AS SELECT DISTINCT u.segment, u.name, r.lo, r.hi "
            "FROM (SELECT unnest(?::VARCHAR[]) AS key, unnest(?::DATE[]) AS lo, unnest(?::DATE[]) AS hi) r "
            "JOIN (SELECT key, segment, name FROM instruments WHERE kind IN ('option', 'future') "
            "UNION ALL SELECT spot, segment, name FROM greek_underlyings WHERE spot IS NOT NULL) u "
            "ON u.key = r.key",
            [[r[0] for r in ranges], [r[1] for r in ranges], [r[2] for r in ranges]],
        )
        con.execute(
            "DELETE FROM greek_days g WHERE EXISTS (SELECT 1 FROM touched t WHERE t.segment = g.segment "
            "AND t.name = g.name AND g.day BETWEEN t.lo AND t.hi)"
        )
        con.execute(
            "INSERT INTO greek_underlyings SELECT DISTINCT segment, name, NULL, 1 FROM touched "
            "ON CONFLICT (segment, name) DO UPDATE SET version = coalesce(greek_underlyings.version, 0) + 1"
        )
        con.execute("DROP TABLE touched")

    def set_greek_spots(self, spots: Mapping[tuple[str, str], str | None]) -> None:
        current = {
            (segment, name): spot
            for segment, name, spot in self._reader()
            .execute("SELECT segment, name, spot FROM greek_underlyings")
            .fetchall()
        }
        pairs = sorted(
            p for p in spots if p not in current or (spots[p] is not None and spots[p] != current[p])
        )
        if not pairs:
            return
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                con.execute(
                    "INSERT INTO greek_underlyings SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), "
                    "unnest(?::VARCHAR[]), 0 ON CONFLICT (segment, name) DO UPDATE SET "
                    "spot = coalesce(excluded.spot, greek_underlyings.spot)",
                    [[p[0] for p in pairs], [p[1] for p in pairs], [spots[p] for p in pairs]],
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise

    def greek_ranges(
        self, skip: Iterable[tuple[str, str, date, date]] = (), busy: Sequence[str] = ()
    ) -> list[tuple[str, str, date, date]]:
        cur = self._reader()
        coverage = cur.execute(
            "SELECT segment, name, min(start_day), max(end_day) FROM instruments WHERE kind = 'option' "
            "AND start_day IS NOT NULL AND end_day IS NOT NULL GROUP BY ALL"
        ).fetchall()
        if busy and coverage:
            waiting = set(
                cur.execute(
                    "SELECT DISTINCT segment, name FROM (SELECT key, segment, name FROM instruments "
                    "WHERE kind IN ('option', 'future') UNION ALL SELECT spot, segment, name "
                    "FROM greek_underlyings WHERE spot IS NOT NULL) u "
                    "WHERE key IN (SELECT unnest(?::VARCHAR[]))",
                    [list(busy)],
                ).fetchall()
            )
            coverage = [c for c in coverage if (c[0], c[1]) not in waiting]
        if not coverage:
            return []
        done: dict[tuple[str, str], set[date]] = {}
        for segment, name, day in cur.execute(
            "SELECT segment, name, day FROM greek_days WHERE day BETWEEN ? AND ?",
            [min(c[2] for c in coverage), max(c[3] for c in coverage)],
        ).fetchall():
            done.setdefault((segment, name), set()).add(day)
        for segment, name, start, end in skip:
            days = done.setdefault((segment, name), set())
            day = start
            while day <= end:
                days.add(day)
                day += timedelta(days=1)
        out = [
            (segment, name, lo, hi)
            for segment, name, first, last in coverage
            for lo, hi in dirty_ranges(first, last, done.get((segment, name), set()))
        ]
        out.sort(key=lambda u: (-u[3].toordinal(), -u[2].toordinal(), u[0], u[1]))
        return out

    def issue_greek_unit(self, unit_id: str, segment: str, name: str, start: date, end: date) -> GreekUnit:
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                row = con.execute(
                    "SELECT version FROM greek_underlyings WHERE segment = ? AND name = ?", [segment, name]
                ).fetchone()
                version = int(row[0] or 0) if row else 0
                con.execute(
                    "DELETE FROM greek_units WHERE issued_at < ?",
                    [datetime.now(IST) - UNIT_KEEP],
                )
                con.execute(
                    "INSERT INTO greek_units VALUES (?, ?, ?, ?, ?, ?, now())",
                    [unit_id, segment, name, start, end, version],
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return GreekUnit(unit_id, segment, name, start, end, version)

    def greek_unit(self, unit_id: str) -> GreekUnit | None:
        row = (
            self._reader()
            .execute(
                "SELECT id, segment, name, start_day, end_day, version FROM greek_units WHERE id = ?",
                [unit_id],
            )
            .fetchone()
        )
        return GreekUnit(row[0], row[1], row[2], row[3], row[4], int(row[5] or 0)) if row else None

    def export_greeks(self, unit: GreekUnit, path: Path) -> int:
        lo, hi = day_bounds_ms(unit.start, unit.end)
        pair = [unit.segment, unit.name]
        prices = ", ".join(f"CAST({c} AS DOUBLE) AS {c}" for c in ("open", "high", "low", "close"))
        return int(
            self._reader()
            .execute(
                "COPY (WITH live AS (SELECT key, segment, instrument_type, expiry, strike, expiry_at, contract_value FROM instruments "
                "WHERE segment = ? AND name = ? AND kind IN ('option', 'future') "
                "UNION ALL SELECT i.key, i.segment, i.instrument_type, i.expiry, i.strike, i.expiry_at, i.contract_value "
                "FROM instruments i JOIN greek_underlyings g ON g.spot = i.key WHERE g.segment = ? AND g.name = ?) "
                "SELECT l.key, l.segment, ?::VARCHAR AS name, l.instrument_type, l.expiry, "
                f"CAST(l.strike AS DOUBLE) AS strike, epoch_ms(c.minute) AS minute, {prices}, c.volume, c.oi, "
                "epoch_ms(l.expiry_at) AS expiry_ms, l.contract_value "
                "FROM live l LEFT JOIN candles c ON l.key = c.key "
                "AND c.minute >= to_timestamp(? / 1000) AND c.minute <= to_timestamp(? / 1000) "
                "WHERE c.minute IS NOT NULL OR (l.instrument_type IN ('CE', 'PE') AND l.expiry >= ?) "
                "UNION ALL SELECT coalesce(k.key, f.segment || ':0'), f.segment, f.name, 'FUT', f.expiry, "
                f"NULL::DOUBLE, epoch_ms(f.minute), {prices}, f.volume, f.oi, NULL::BIGINT, NULL::DOUBLE FROM future_candles f "
                "LEFT JOIN future_contracts k ON k.segment = f.segment AND k.name = f.name AND k.expiry = f.expiry "
                "WHERE f.segment = ? AND f.name = ? "
                "AND f.minute >= to_timestamp(? / 1000) AND f.minute <= to_timestamp(? / 1000) "
                "AND f.expiry NOT IN (SELECT expiry FROM instruments WHERE segment = ? AND name = ? "
                "AND kind = 'future' AND expiry IS NOT NULL) "
                "ORDER BY minute, key) TO ? (FORMAT parquet)",
                [*pair, *pair, unit.name, lo, hi, unit.start, *pair, lo, hi, *pair, str(path)],
            )
            .fetchone()[0]
        )

    def ingest_greeks(
        self, unit: GreekUnit, path: Path | None, straddles: Path | None = None
    ) -> tuple[int, bool]:
        lo, hi = day_bounds_ms(unit.start, unit.end)
        days = []
        day = unit.start
        while day <= unit.end:
            days.append(day)
            day += timedelta(days=1)
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                row = con.execute(
                    "SELECT version FROM greek_underlyings WHERE segment = ? AND name = ?",
                    [unit.segment, unit.name],
                ).fetchone()
                if (int(row[0] or 0) if row else 0) != unit.version:
                    con.execute("ROLLBACK")
                    return 0, True
                con.execute(
                    "CREATE OR REPLACE TEMP TABLE options AS SELECT key FROM instruments "
                    "WHERE segment = ? AND name = ? AND kind = 'option'",
                    [unit.segment, unit.name],
                )
                if path is not None:
                    con.execute(
                        "CREATE OR REPLACE TEMP TABLE incoming AS SELECT DISTINCT ON (g.key, g.minute) g.* "
                        f"FROM read_csv(?, header = true, columns = {GREEK_CSV_TYPES}) g "
                        "SEMI JOIN options o ON o.key = g.key WHERE g.minute BETWEEN ? AND ?",
                        [str(path), lo, hi],
                    )
                else:
                    con.execute(
                        "CREATE OR REPLACE TEMP TABLE incoming (key VARCHAR, minute BIGINT, iv DOUBLE, "
                        "delta DOUBLE, gamma DOUBLE, theta DOUBLE, vega DOUBLE, forward DOUBLE, tte DOUBLE, "
                        "model UTINYINT, source UTINYINT)"
                    )
                con.execute(
                    "DELETE FROM greeks WHERE key IN (SELECT key FROM options) "
                    "AND minute >= to_timestamp(? / 1000) AND minute <= to_timestamp(? / 1000)",
                    [lo, hi],
                )
                inserted = con.execute(
                    "INSERT INTO greeks SELECT key, to_timestamp(minute / 1000), iv, delta, gamma, theta, vega, "
                    "forward, tte, model, source FROM incoming ORDER BY key, minute"
                ).fetchone()[0]
                con.execute(
                    "DELETE FROM straddles WHERE segment = ? AND name = ? "
                    "AND minute >= to_timestamp(? / 1000) AND minute <= to_timestamp(? / 1000)",
                    [unit.segment, unit.name, lo, hi],
                )
                if straddles is not None:
                    types, values = straddle_csv_columns(straddles)
                    con.execute(
                        "INSERT INTO straddles (segment, name, expiry, minute, strike, price, volume, oi, iv, open, "
                        "high, low, synthetic_open, synthetic_close) "
                        "SELECT DISTINCT ON (s.expiry, s.minute) ?, ?, s.expiry, "
                        f"to_timestamp(s.minute / 1000), {values} "
                        f"FROM read_csv(?, header = true, columns = {types}) s "
                        "WHERE s.minute BETWEEN ? AND ? AND EXISTS (SELECT 1 FROM instruments i "
                        "WHERE i.kind = 'option' AND i.segment = ? AND i.name = ? AND i.expiry = s.expiry) "
                        "ORDER BY s.expiry, s.minute",
                        [unit.segment, unit.name, str(straddles), lo, hi, unit.segment, unit.name],
                    )
                counts = {
                    EPOCH + timedelta(days=int(n)): int(c)
                    for n, c in con.execute(
                        f"SELECT (minute + {IST_OFFSET_MS}) // 86400000, count(*) FROM incoming GROUP BY 1"
                    ).fetchall()
                }
                con.execute(
                    "INSERT INTO greek_days SELECT ?, ?, unnest(?::DATE[]), unnest(?::BIGINT[]), now() "
                    "ON CONFLICT (segment, name, day) DO UPDATE SET rows = excluded.rows, "
                    "computed_at = excluded.computed_at",
                    [unit.segment, unit.name, days, [int(counts.get(d, 0)) for d in days]],
                )
                con.execute("DROP TABLE incoming")
                con.execute("DROP TABLE options")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return int(inserted), False

    def greek_rows(self, key: str, start: int, end: int) -> list[tuple]:
        return (
            self._reader()
            .execute(
                f"SELECT {GREEK_FIELDS} FROM greeks WHERE key = ? AND minute >= to_timestamp(? / 1000) "
                "AND minute <= to_timestamp(? / 1000)",
                [key, start, end],
            )
            .fetchall()
        )

    def straddle_rows(
        self, segment: str, name: str, expiry: date, start: int | None, end: int | None, limit: int
    ) -> list[tuple]:
        where, params = ["segment = ?", "name = ?", "expiry = ?"], [segment, name, expiry]
        if start is not None:
            where.append("minute >= to_timestamp(? / 1000)")
            params.append(start)
        if end is not None:
            where.append("minute <= to_timestamp(? / 1000)")
            params.append(end)
        rows = (
            self._reader()
            .execute(
                f"SELECT {STRADDLE_FIELDS} FROM straddles WHERE {' AND '.join(where)} "
                "ORDER BY minute DESC LIMIT ?",
                [*params, limit],
            )
            .fetchall()
        )
        return rows[::-1]

    def straddle_expiries(self, segment: str, name: str) -> list[dict[str, Any]]:
        return [
            {"expiry": expiry.isoformat(), "rows": int(rows), "first": int(first), "last": int(last)}
            for expiry, rows, first, last in self._reader()
            .execute(
                "SELECT expiry, count(*), epoch_ms(min(minute)), epoch_ms(max(minute)) FROM straddles "
                "WHERE segment = ? AND name = ? GROUP BY expiry ORDER BY expiry",
                [segment, name],
            )
            .fetchall()
        ]

    def day_coverage(
        self, since: date, keys: Sequence[str] | None = None
    ) -> dict[tuple[str, str, date], tuple[int, int]]:
        out: dict[tuple[str, str, date], tuple[int, int]] = {}
        if keys is not None and not keys:
            return out
        reader = self._reader()
        only = "" if keys is None else " AND key IN (SELECT unnest(?::VARCHAR[]))"
        params: list[Any] = [day_start_ms(since)] + ([] if keys is None else [list(keys)])
        for table in ("candles", "greeks"):
            rows = reader.execute(
                f"SELECT key, CAST(timezone('Asia/Kolkata', minute) AS DATE), epoch_ms(max(minute)), count(*) "
                f"FROM {table} WHERE minute >= to_timestamp(? / 1000){only} GROUP BY ALL",
                params,
            ).fetchall()
            out.update({(table, key, day): (int(last), int(count)) for key, day, last, count in rows})
        return out

    def candle_minutes(self, day: date, keys: Sequence[str]) -> dict[str, set[int]]:
        lo, hi = day_bounds_ms(day, day)
        rows = (
            self._reader()
            .execute(
                "SELECT key, list(epoch_ms(minute)) FROM candles WHERE key IN (SELECT unnest(?::VARCHAR[])) "
                "AND minute BETWEEN to_timestamp(? / 1000) AND to_timestamp(? / 1000) GROUP BY key",
                [list(keys), lo, hi],
            )
            .fetchall()
        )
        return {key: set(minutes) for key, minutes in rows}

    def refill_tries(self, since: date) -> dict[tuple[str, date], int]:
        rows = self._reader().execute("SELECT key, day, tries FROM refills WHERE day >= ?", [since]).fetchall()
        return {(key, day): int(tries) for key, day, tries in rows}

    def reopen(self, gaps: Sequence[tuple[str, date]]) -> list[tuple[str, date]]:
        if not gaps:
            return []
        reopened = []
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                for key, day in gaps:
                    row = con.execute(
                        "SELECT i.end_day, coalesce(r.tries, 0) FROM instruments i "
                        "LEFT JOIN refills r ON r.key = i.key AND r.day = ? WHERE i.key = ?",
                        [day, key],
                    ).fetchone()
                    if row is None or row[0] is None or row[0] < day or row[1] >= MAX_REFILLS:
                        continue
                    con.execute(
                        "UPDATE instruments SET end_day = ?, updated_at = now() WHERE key = ?",
                        [day - timedelta(days=1), key],
                    )
                    con.execute(
                        "INSERT INTO refills VALUES (?, ?, 1, now()) ON CONFLICT (key, day) DO UPDATE "
                        "SET tries = refills.tries + 1, tried_at = now()",
                        [key, day],
                    )
                    reopened.append((key, day))
                con.execute("DELETE FROM refills WHERE day < current_date - INTERVAL 30 DAY")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return reopened

    def straddle_days(
        self, since: date, names: Sequence[str] | None = None
    ) -> dict[tuple[str, str, date, date], int]:
        if names is not None and not names:
            return {}
        only = "" if names is None else " AND name IN (SELECT unnest(?::VARCHAR[]))"
        rows = (
            self._reader()
            .execute(
                "SELECT segment, name, expiry, CAST(timezone('Asia/Kolkata', minute) AS DATE), epoch_ms(max(minute)) "
                f"FROM straddles WHERE minute >= to_timestamp(? / 1000){only} GROUP BY ALL",
                [day_start_ms(since)] + ([] if names is None else [list(names)]),
            )
            .fetchall()
        )
        return {(segment, name, expiry, day): int(last) for segment, name, expiry, day, last in rows}

    def greek_summary(self) -> dict[str, int]:
        cur = self._reader()
        rows = cur.execute("SELECT count(*) FROM greeks").fetchone()[0]
        days = cur.execute("SELECT count(DISTINCT day) FROM greek_days WHERE rows > 0").fetchone()[0]
        straddles = cur.execute("SELECT count(*) FROM straddles").fetchone()[0]
        return {
            "rows": int(rows),
            "days": int(days),
            "pending": len(self.greek_ranges()),
            "straddles": int(straddles),
        }


UNGUARDED = frozenset({"open", "close", "using", "close_if_idle"})


def _guarded(method):
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self.using():
            return method(self, *args, **kwargs)

    return run


for _owner in (DailyStore, HistoryStore):
    for _name, _method in list(vars(_owner).items()):
        if not _name.startswith("_") and _name not in UNGUARDED and inspect.isfunction(_method):
            setattr(HistoryStore, _name, _guarded(_method))
