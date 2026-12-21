from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from core.marketdata import store

from ...config.settings import settings as app_settings
from ...database.stream_live import GREEK_COLUMNS, _write_greeks_parquet, _write_parquet

CANDLES_DIR = "candles"
GREEKS_DIR = "greeks"


def candles_dir() -> Path:
    return app_settings.data_dir / CANDLES_DIR / "1m"


def greeks_dir() -> Path:
    return app_settings.data_dir / GREEKS_DIR / "1m"


EXPORT_KEYS = 64


def _greek_row(row):
    item = row.to_dict()
    return [
        row.key,
        row.minute,
        *("" if item[column] is None else repr(item[column]) for column in GREEK_COLUMNS),
        item["model"],
        item["forward_source"],
    ]


def _candle_row(c):
    return [
        c.key,
        c.minute,
        c.open / 100,
        c.high / 100,
        c.low / 100,
        c.close / 100,
        c.volume,
        c.oi,
        c.ticks,
        c.source,
    ]


async def _export(redis, day: date, keys: list[str], read, convert, write, out: Path) -> int:
    if not keys:
        return 0
    loop = asyncio.get_running_loop()
    count = 0

    def rows():
        nonlocal count
        for start in range(0, len(keys), EXPORT_KEYS):
            batch = read(redis, day, keys[start : start + EXPORT_KEYS])
            for row in asyncio.run_coroutine_threadsafe(batch, loop).result():
                count += 1
                yield convert(row)

    await asyncio.to_thread(write, rows(), out)
    return count


async def persist_greeks(redis, day: date) -> int:
    keys = await store.greek_day_keys(redis, day)
    return await _export(
        redis,
        day,
        keys,
        store.day_greeks,
        _greek_row,
        _write_greeks_parquet,
        greeks_dir() / f"{day.isoformat()}.parquet",
    )


async def persist_day(redis, day: date) -> int:
    keys = await store.day_keys(redis, day)
    return await _export(
        redis,
        day,
        keys,
        store.day_candles,
        _candle_row,
        _write_parquet,
        candles_dir() / f"{day.isoformat()}.parquet",
    )
