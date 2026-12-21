from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb

from core.catalog.instruments import (
    BROKER_IDS,
    INSTRUMENT_COLUMNS,
    INSTRUMENTS_FILE,
    SIMULATED_BROKERS,
    symbols_file,
)

from .normalise import lit

BROKER_FIELDS = ("symbol", "token", "exchange", "lot_size", "freeze_qty", "qty_multiplier")
MAX_WORDS = 6


def available_brokers(folder: Path) -> list[str]:
    return [broker for broker in BROKER_IDS if (folder / symbols_file(broker)).is_file()]


def simulated(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "symbol": item["symbol"],
        "token": str(item["token"]),
        "exchange": item["exchange"],
        "lot_size": item["lot_size"],
        "freeze_qty": item["freeze_qty"],
        "qty_multiplier": 1,
    }


def _select(
    folder: Path, where: list[str], params: list[Any], order: str, limit: int
) -> tuple[list[str], list[dict]]:
    brokers = available_brokers(folder)
    columns = [f"i.{c}" for c in INSTRUMENT_COLUMNS]
    joins = []
    for n, broker in enumerate(brokers):
        alias = f"b{n}"
        columns += [f"{alias}.{f} AS {broker}__{f}" for f in BROKER_FIELDS]
        joins.append(
            f"LEFT JOIN read_parquet({lit(folder / symbols_file(broker))}) {alias} ON {alias}.key = i.key"
        )
    sql = (
        f"SELECT {', '.join(columns)} FROM read_parquet({lit(folder / INSTRUMENTS_FILE)}) i "
        + " ".join(joins)
        + (" WHERE " + " AND ".join(where) if where else "")
        + f" ORDER BY {order} LIMIT {int(limit)}"
    )
    con = duckdb.connect()
    try:
        cursor = con.execute(sql, params)
        names = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
    finally:
        con.close()
    out = []
    for row in rows:
        record = dict(zip(names, row, strict=True))
        item = {c: record[c] for c in INSTRUMENT_COLUMNS}
        item["brokers"] = {}
        for broker in brokers:
            values = {f: record[f"{broker}__{f}"] for f in BROKER_FIELDS}
            item["brokers"][broker] = values if values["symbol"] is not None else None
        for broker in SIMULATED_BROKERS:
            item["brokers"][broker] = simulated(item)
        out.append(item)
    return brokers, out


def search(folder: Path, q: str, segment: str | None, limit: int) -> tuple[list[str], list[dict], bool]:
    words = q.upper().split()[:MAX_WORDS]
    brokers = available_brokers(folder)
    where: list[str] = []
    params: list[Any] = []
    for word in words:
        like = f"%{word}%"
        fields = ["i.display_name", "i.symbol", "i.name", *(f"b{n}.symbol" for n in range(len(brokers)))]
        where.append("(" + " OR ".join(f"{f} ILIKE ?" for f in fields) + " OR i.key = ?)")
        params += [like] * len(fields) + [word]
    if segment:
        where.append("i.segment = ?")
        params.append(segment)
    exact = " ".join(words)
    order = (
        "CASE WHEN upper(i.name) = ? OR upper(i.display_name) = ? OR upper(i.symbol) = ? OR i.key = ?"
        " THEN 0 ELSE 1 END, "
        "CASE i.instrument_type WHEN 'INDEX' THEN 0 WHEN 'EQ' THEN 1 WHEN 'FUT' THEN 2 ELSE 3 END, "
        "i.expiry NULLS FIRST, i.strike NULLS FIRST, "
        "CASE i.exchange WHEN 'NSE' THEN 0 WHEN 'BSE' THEN 1 ELSE 2 END, i.instrument_type, i.display_name"
    )
    params += [exact] * 4
    brokers, rows = _select(folder, where, params, order, limit + 1)
    return brokers, rows[:limit], len(rows) > limit


def get(folder: Path, key: str) -> dict | None:
    _, rows = _select(folder, ["i.key = ?"], [key], "i.key", 1)
    return rows[0] if rows else None
