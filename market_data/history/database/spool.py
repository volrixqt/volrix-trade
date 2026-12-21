from __future__ import annotations

import csv
import logging
from pathlib import Path

from core.marketdata.daily import CSV_COLUMNS as DAILY_COLUMNS
from core.marketdata.history import (
    CSV_COLUMNS,
)

log = logging.getLogger("volrix.history")


class SpoolMixin:
    def clean_spool(self) -> None:
        try:
            self.spool.mkdir(parents=True, exist_ok=True)
            for path in [
                *chunk_files(self.spool),
                *self.spool.glob("greeks-out-*.csv"),
                *self.spool.glob("daily-*.csv"),
            ]:
                path.unlink(missing_ok=True)
        except OSError:
            log.warning("Couldn't clean the history spool %s", self.spool, exc_info=True)


def chunk_files(spool: Path) -> list[Path]:
    return sorted(spool.glob("chunk-*.csv"))


def write_daily(path: Path, key: str, rows, header: bool) -> None:
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if header:
            writer.writerow(DAILY_COLUMNS)
        writer.writerows(
            (key, day.isoformat(), o / 100, h / 100, low / 100, c / 100, v) for day, o, h, low, c, v, *_ in rows
        )


def write_rows(path: Path, key: str, rows, header: bool) -> None:
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if header:
            writer.writerow(CSV_COLUMNS)
        writer.writerows(
            (key, minute, o, h, low, c, v, "" if oi is None else oi, source)
            for minute, o, h, low, c, v, oi, source in rows
        )
