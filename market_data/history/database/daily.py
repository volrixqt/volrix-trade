from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

DAILY_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS daily_candles (key VARCHAR NOT NULL, day DATE NOT NULL, open DOUBLE NOT NULL, "
    "high DOUBLE NOT NULL, low DOUBLE NOT NULL, close DOUBLE NOT NULL, volume BIGINT NOT NULL, "
    "PRIMARY KEY (key, day))",
    "CREATE TABLE IF NOT EXISTS daily_instruments (key VARCHAR PRIMARY KEY, segment VARCHAR, name VARCHAR, "
    "wanted BOOLEAN, start_day DATE, end_day DATE, rows BIGINT, updated_at TIMESTAMPTZ)",
)
DAILY_CSV_TYPES = (
    "{'key': 'VARCHAR', 'day': 'DATE', 'open': 'DOUBLE', 'high': 'DOUBLE', 'low': 'DOUBLE', "
    "'close': 'DOUBLE', 'volume': 'BIGINT'}"
)
DAILY_FIELDS = "key, segment, name, wanted, start_day, end_day, rows"


@dataclass(frozen=True)
class DailyEntry:
    key: str
    segment: str
    name: str


@dataclass(frozen=True)
class DailyChunkItem:
    key: str
    start: date
    end: date
    rows: int


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def daily_out(row: tuple) -> dict[str, Any]:
    key, segment, name, wanted, start, end, rows = row
    return {
        "key": key,
        "segment": segment,
        "name": name,
        "wanted": bool(wanted),
        "start_day": _iso(start),
        "end_day": _iso(end),
        "rows": int(rows or 0),
    }


class DailyStore:
    def set_daily(self, entries: Sequence[DailyEntry]) -> None:
        every = list({e.key: e for e in entries}.values())
        current = {
            key: (segment, name, bool(wanted))
            for key, segment, name, wanted in self._reader()
            .execute("SELECT key, segment, name, wanted FROM daily_instruments")
            .fetchall()
        }
        unique = [e for e in every if current.get(e.key) != (e.segment, e.name, True)]
        keys = {e.key for e in every}
        if not unique and not any(row[2] and key not in keys for key, row in current.items()):
            return
        columns = [
            [e.key for e in unique],
            [e.segment for e in unique],
            [e.name for e in unique],
        ]
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                if unique:
                    con.execute(
                        "INSERT INTO daily_instruments (key, segment, name, wanted, rows, updated_at) "
                        "SELECT key, segment, name, true, 0, now() FROM (SELECT unnest(?::VARCHAR[]) AS key, "
                        "unnest(?::VARCHAR[]) AS segment, unnest(?::VARCHAR[]) AS name) "
                        "ON CONFLICT (key) DO UPDATE SET segment = excluded.segment, name = excluded.name, "
                        "wanted = true",
                        columns,
                    )
                con.execute(
                    "UPDATE daily_instruments SET wanted = false "
                    "WHERE wanted AND key NOT IN (SELECT unnest(?::VARCHAR[]))",
                    [sorted(keys)],
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise

    def daily_through(self) -> dict[str, date | None]:
        rows = self._reader().execute("SELECT key, end_day FROM daily_instruments WHERE wanted").fetchall()
        return {key: end for key, end in rows}

    def ingest_daily(self, path: Path | None, items: Sequence[DailyChunkItem]) -> int:
        if not items:
            return 0
        keys = list(dict.fromkeys(item.key for item in items))
        with self.lock:
            con = self._writer()
            con.execute("BEGIN")
            try:
                known = [
                    row[0]
                    for row in con.execute(
                        "SELECT key FROM daily_instruments WHERE key IN (SELECT unnest(?::VARCHAR[]))", [keys]
                    ).fetchall()
                ]
                ranges = [item for item in items if item.key in known]
                inserted = 0
                if path is not None and ranges:
                    con.execute(
                        "CREATE OR REPLACE TEMP TABLE daily_chunk AS SELECT DISTINCT ON (c.key, c.day) c.* "
                        f"FROM read_csv(?, header = true, columns = {DAILY_CSV_TYPES}) c "
                        "SEMI JOIN (SELECT unnest(?::VARCHAR[]) AS key, unnest(?::DATE[]) AS lo, "
                        "unnest(?::DATE[]) AS hi) r ON c.key = r.key AND c.day BETWEEN r.lo AND r.hi "
                        "WHERE c.open IS NOT NULL AND c.high IS NOT NULL AND c.low IS NOT NULL "
                        "AND c.close IS NOT NULL",
                        [str(path), [r.key for r in ranges], [r.start for r in ranges], [r.end for r in ranges]],
                    )
                    inserted = con.execute(
                        "INSERT INTO daily_candles SELECT key, day, open, high, low, close, coalesce(volume, 0) "
                        "FROM daily_chunk ORDER BY key, day ON CONFLICT (key, day) DO UPDATE SET "
                        "open = excluded.open, high = excluded.high, low = excluded.low, close = excluded.close, "
                        "volume = excluded.volume"
                    ).fetchone()[0]
                    con.execute("DROP TABLE daily_chunk")
                touched = sorted({r.key for r in ranges})
                if touched:
                    con.execute(
                        "UPDATE daily_instruments SET start_day = s.first, end_day = s.last, rows = s.n, "
                        "updated_at = now() FROM (SELECT key, min(day) AS first, max(day) AS last, count(*) AS n "
                        "FROM daily_candles WHERE key IN (SELECT unnest(?::VARCHAR[])) GROUP BY key) s "
                        "WHERE daily_instruments.key = s.key",
                        [touched],
                    )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return int(inserted)

    def daily_lookup(
        self, key: str | None = None, name: str | None = None, segments: Sequence[str] = ()
    ) -> dict[str, Any] | None:
        cur = self._reader()
        if key:
            row = cur.execute(f"SELECT {DAILY_FIELDS} FROM daily_instruments WHERE key = ?", [key]).fetchone()
            return daily_out(row) if row else None
        if not name:
            return None
        where, params = ["upper(name) = ?"], [name.upper()]
        if segments:
            where.append(f"segment IN ({', '.join('?' * len(segments))})")
            params += list(segments)
        rows = cur.execute(
            f"SELECT {DAILY_FIELDS} FROM daily_instruments WHERE {' AND '.join(where)} "
            "ORDER BY CASE WHEN segment LIKE '%_INDEX' THEN 0 ELSE 1 END, wanted DESC, rows DESC, key",
            params,
        ).fetchall()
        return daily_out(rows[0]) if rows else None

    def daily_rows(
        self, key: str, start: date | None, end: date | None, limit: int, newest: bool = True
    ) -> list[tuple]:
        where, params = ["key = ?"], [key]
        if start is not None:
            where.append("day >= ?")
            params.append(start)
        if end is not None:
            where.append("day <= ?")
            params.append(end)
        order = "DESC" if newest else "ASC"
        rows = (
            self._reader()
            .execute(
                f"SELECT day, open, high, low, close, volume FROM daily_candles WHERE {' AND '.join(where)} "
                f"ORDER BY day {order} LIMIT ?",
                [*params, max(1, limit)],
            )
            .fetchall()
        )
        return list(reversed(rows)) if newest else rows

    def daily_summary(self) -> dict[str, Any]:
        wanted, stored, rows, first, last = (
            self._reader()
            .execute(
                "SELECT count(*) FILTER (WHERE wanted), count(*) FILTER (WHERE rows > 0), coalesce(sum(rows), 0), "
                "min(start_day), max(end_day) FROM daily_instruments"
            )
            .fetchone()
        )
        return {
            "wanted": int(wanted or 0),
            "stored": int(stored or 0),
            "rows": int(rows or 0),
            "first": _iso(first),
            "last": _iso(last),
        }

    @staticmethod
    def _daily_of(cur, keys: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not keys:
            return {}
        rows = cur.execute(
            "SELECT key, start_day, end_day, rows FROM daily_instruments "
            f"WHERE key IN ({', '.join('?' * len(keys))}) AND rows > 0",
            list(keys),
        ).fetchall()
        return {key: {"start_day": _iso(s), "end_day": _iso(e), "rows": int(n or 0)} for key, s, e, n in rows}

    @staticmethod
    def _delete_daily(con, keys: Sequence[str]) -> int:
        deleted = con.execute(
            "DELETE FROM daily_candles WHERE key IN (SELECT unnest(?::VARCHAR[]))", [list(keys)]
        ).fetchone()[0]
        con.execute("DELETE FROM daily_instruments WHERE key IN (SELECT unnest(?::VARCHAR[]))", [list(keys)])
        return int(deleted)
