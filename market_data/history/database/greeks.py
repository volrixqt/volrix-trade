from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from ..config.greeks import READ_THREADS

EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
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


def read_unit(path: Path, contract_type: Any) -> tuple[list[Any], dict[str, Any]]:
    import duckdb

    prices = ", ".join(f"CAST(u.{c} AS DOUBLE) AS {c}" for c in ("open", "high", "low", "close"))
    con = duckdb.connect(config={"threads": READ_THREADS})
    try:
        con.execute("CREATE TEMP TABLE unit AS SELECT * FROM read_parquet(?)", [str(path)])
        columns = {row[0] for row in con.execute("DESCRIBE unit").fetchall()}
        oi = "CAST(u.oi AS DOUBLE)" if "oi" in columns else "NULL"
        settles = "CAST(expiry_ms AS BIGINT)" if "expiry_ms" in columns else "NULL::BIGINT"
        values = "CAST(contract_value AS DOUBLE)" if "contract_value" in columns else "NULL::DOUBLE"
        found = con.execute(
            f"SELECT DISTINCT ON (key, instrument_type, expiry, strike) key, segment, name, instrument_type, "
            f"expiry, strike, {settles}, {values} FROM unit "
            "ORDER BY key, instrument_type, expiry NULLS FIRST, strike NULLS FIRST"
        ).fetchall()
        contracts = [
            contract_type(
                key=key,
                segment=segment,
                name=name,
                instrument_type=itype,
                expiry=expiry,
                strike=None if strike is None else float(strike),
                **({} if at is None else {"expiry_ms": int(at)}),
                **({} if value is None else {"contract_value": float(value)}),
            )
            for key, segment, name, itype, expiry, strike, at, value in found
        ]
        con.execute(
            "CREATE TEMP TABLE contracts AS SELECT unnest(?::VARCHAR[]) AS key, unnest(?::VARCHAR[]) AS itype, "
            "unnest(?::DATE[]) AS expiry, unnest(?::DOUBLE[]) AS strike, unnest(range(?)) AS idx",
            [
                [row[0] for row in found],
                [row[3] for row in found],
                [row[4] for row in found],
                [row[5] for row in found],
                len(found),
            ],
        )
        bars = con.execute(
            "SELECT CAST(c.idx AS INTEGER) AS contract, CAST(u.minute AS BIGINT) AS minute, "
            f"{prices}, CAST(u.volume AS BIGINT) AS volume, "
            f"coalesce({oi}, 'NaN'::DOUBLE) AS oi "
            "FROM unit u JOIN contracts c ON c.key = u.key AND c.itype = u.instrument_type "
            "AND c.expiry IS NOT DISTINCT FROM u.expiry AND c.strike IS NOT DISTINCT FROM u.strike "
            "WHERE u.minute IS NOT NULL ORDER BY u.minute, c.idx"
        ).fetchnumpy()
    finally:
        con.close()
    return contracts, bars


def write_output(path: Path, contracts: list[Any], out: dict[str, Any]) -> int:
    import duckdb

    rows = len(out["contract"])
    if not rows:
        return 0
    con = duckdb.connect(config={"threads": READ_THREADS})
    try:
        con.register("result", {name: out[name] for name in out})
        con.execute(
            "CREATE TEMP TABLE keys AS SELECT unnest(?::VARCHAR[]) AS key, unnest(range(?)) AS idx",
            [[c.key for c in contracts], len(contracts)],
        )
        con.execute(
            "COPY (SELECT k.key, r.minute, r.iv, r.delta, r.gamma, r.theta, r.vega, r.forward, r.tte, "
            "r.model, r.source FROM result r JOIN keys k ON k.idx = r.contract ORDER BY k.key, r.minute) "
            "TO ? (HEADER, DELIMITER ',')",
            [str(path)],
        )
    finally:
        con.close()
    return rows


def write_straddles(path: Path, segment: str, name: str, found: dict[str, Any]) -> int:
    import duckdb
    import numpy as np

    rows = len(found["minute"])
    if not rows:
        return 0
    con = duckdb.connect(config={"threads": READ_THREADS})
    try:
        values = {
            name: np.asarray(found[name], dtype=np.float64) if name in found else np.full(rows, np.nan)
            for name in STRADDLE_VALUES
        }
        con.register(
            "result",
            {
                "expiry": np.asarray(found["expiry"], dtype=np.int64) - EPOCH_ORDINAL,
                "minute": np.asarray(found["minute"], dtype=np.int64),
                **values,
            },
        )
        con.execute(
            "COPY (SELECT ?::VARCHAR AS segment, ?::VARCHAR AS name, DATE '1970-01-01' + CAST(expiry AS INTEGER) "
            f"AS expiry, minute, {', '.join(STRADDLE_VALUES)} FROM result ORDER BY expiry, minute) "
            "TO ? (HEADER, DELIMITER ',')",
            [segment, name, str(path)],
        )
    finally:
        con.close()
    return rows
