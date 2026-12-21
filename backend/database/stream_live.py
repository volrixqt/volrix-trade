from __future__ import annotations

import csv
import os
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Result, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount

GREEK_COLUMNS = ("iv", "delta", "gamma", "theta", "vega", "forward", "tte")


async def account_labels(db: AsyncSession, account_ids: set[Any]) -> Result[tuple[int, str]]:
    return await db.execute(
        select(BrokerAccount.id, BrokerAccount.label).where(BrokerAccount.id.in_(account_ids))
    )


async def accounts(db: AsyncSession) -> Sequence[BrokerAccount]:
    return (await db.scalars(select(BrokerAccount))).all()


def _write_csv(header: list[str], rows: Iterable) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="") as handle:
        name = handle.name
        try:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        except BaseException:
            handle.close()
            os.unlink(name)
            raise
    return name


def _write_greeks_parquet(rows: Iterable, out: Path) -> None:
    import duckdb

    out.parent.mkdir(parents=True, exist_ok=True)
    name = _write_csv(["key", "minute", *GREEK_COLUMNS, "model", "forward_source"], rows)
    partial = out.with_suffix(".partial")
    numbers = ", ".join(f"'{column}': 'DOUBLE'" for column in GREEK_COLUMNS)
    try:
        con = duckdb.connect()
        con.execute(
            f"COPY (SELECT key, to_timestamp(minute / 1000) AS minute, {', '.join(GREEK_COLUMNS)}, model, "
            "forward_source FROM read_csv(?, header = true, columns = {'key': 'VARCHAR', 'minute': 'BIGINT', "
            f"{numbers}, 'model': 'VARCHAR', 'forward_source': 'VARCHAR'}}) ORDER BY key, minute) "
            "TO ? (FORMAT parquet, COMPRESSION zstd)",
            [name, str(partial)],
        )
        con.close()
        os.replace(partial, out)
    finally:
        os.unlink(name)
        partial.unlink(missing_ok=True)


def _write_parquet(rows: Iterable, out: Path) -> None:
    import duckdb

    out.parent.mkdir(parents=True, exist_ok=True)
    name = _write_csv(
        ["key", "minute", "open", "high", "low", "close", "volume", "oi", "ticks", "source"], rows
    )
    partial = out.with_suffix(".partial")
    try:
        con = duckdb.connect()
        con.execute(
            "COPY (SELECT key, to_timestamp(minute / 1000) AS minute, open, high, low, close, volume, oi, "
            "ticks, source FROM read_csv(?, header = true, columns = {'key': 'VARCHAR', 'minute': 'BIGINT', "
            "'open': 'DECIMAL(18,2)', 'high': 'DECIMAL(18,2)', 'low': 'DECIMAL(18,2)', "
            "'close': 'DECIMAL(18,2)', 'volume': 'BIGINT', 'oi': 'BIGINT', 'ticks': 'INTEGER', "
            "'source': 'VARCHAR'}) ORDER BY key, minute) TO ? (FORMAT parquet, COMPRESSION zstd)",
            [name, str(partial)],
        )
        con.close()
        os.replace(partial, out)
    finally:
        os.unlink(name)
        partial.unlink(missing_ok=True)
