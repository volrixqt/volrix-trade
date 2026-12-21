from __future__ import annotations

import json
import logging
import time
import zlib
from collections.abc import Callable, Iterable
from datetime import date, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.marketdata.daily import daily_request, decode_daily
from core.marketdata.history import day_start_ms
from core.marketdata.reads import MAX_KEYS, candles_request, decode_reply
from core.marketdata.ticks import Candle, GreekRow
from core.messaging.messaging import HISTORY_CANDLES, HISTORY_CONTINUOUS, HISTORY_DAILY

if TYPE_CHECKING:
    import polars as pl

CANDLE_FIELDS = ("open", "high", "low", "close", "volume", "oi")
GREEK_FIELDS = ("iv", "delta", "gamma", "theta", "vega")
REQUEST_TIMEOUT = 15.0
FAIL_PAUSE = 30.0
MAX_PAGES = 1000
CONTINUOUS_ROWS = 60_000
IST = timezone(timedelta(hours=5, minutes=30))
DAILY_TYPES = {
    "date": "Date",
    "open": "Float64",
    "high": "Float64",
    "low": "Float64",
    "close": "Float64",
    "volume": "Int64",
}

log = logging.getLogger("volrix.strategy.data")


class Requests:
    def __init__(
        self,
        transport: Any,
        timeout: float = REQUEST_TIMEOUT,
        pause: float = FAIL_PAUSE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.timeout = timeout
        self.pause = pause
        self.clock = clock
        self.failed_at: float | None = None
        self.pages = 0

    def _failed(self, reason: str) -> None:
        if self.failed_at is None:
            log.warning("Earlier days aren't available from the history service (%s); using saved day files", reason)
        self.failed_at = self.clock()

    def read(
        self, keys: Iterable[str], first: date, last: date
    ) -> tuple[list[Candle], list[GreekRow]] | None:
        if self.failed_at is not None and self.clock() - self.failed_at < self.pause:
            return None
        keys = sorted(set(keys))
        candles: list[Candle] = []
        greeks: list[GreekRow] = []
        for start in range(0, len(keys), MAX_KEYS):
            found = self._read_chunk(keys[start : start + MAX_KEYS], first, last)
            if found is None:
                return None
            candles += found[0]
            greeks += found[1]
        self.failed_at = None
        return candles, greeks

    def _read_chunk(
        self, keys: list[str], first: date, last: date
    ) -> tuple[list[Candle], list[GreekRow]] | None:
        candles: list[Candle] = []
        greeks: list[GreekRow] = []
        after = None
        for _ in range(MAX_PAGES):
            payload = candles_request(keys, first.isoformat(), last.isoformat(), after)
            try:
                meta, found, rows = decode_reply(
                    self.transport.request_bytes(HISTORY_CANDLES, payload, self.timeout)
                )
            except Exception as exc:
                self._failed(str(exc) or type(exc).__name__)
                return None
            self.pages += 1
            if not meta.get("ok"):
                self._failed(str(meta.get("error") or "refused"))
                return None
            candles += found
            greeks += rows
            following = meta.get("next")
            if not following or tuple(following) == after:
                break
            after = (str(following[0]), int(following[1]))
        return candles, greeks


def continuous(
    transport: Any,
    segment: str,
    name: str,
    rank: int,
    first: date,
    last: date,
    timeout: float = REQUEST_TIMEOUT,
) -> list[list] | None:
    page = continuous_page(transport, segment, name, rank, first, last, timeout)
    return None if page is None else page[0]


def wire_moment(moment: date | int) -> str | int:
    return moment.isoformat() if isinstance(moment, date) else int(moment)


def continuous_page(
    transport: Any,
    segment: str,
    name: str,
    rank: int,
    first: date | int,
    last: date | int,
    timeout: float = REQUEST_TIMEOUT,
) -> tuple[list[list], bool] | None:
    payload = {
        "segment": segment,
        "name": name,
        "rank": rank,
        "start": wire_moment(first),
        "end": wire_moment(last),
    }
    try:
        reply = json.loads(zlib.decompress(transport.request_bytes(HISTORY_CONTINUOUS, payload, timeout)))
    except Exception as exc:
        log.warning(
            "Continuous futures for %s aren't available from the history service (%s)",
            name,
            str(exc) or type(exc).__name__,
        )
        return None
    if not isinstance(reply, dict) or not reply.get("ok"):
        log.warning(
            "Continuous futures for %s were refused (%s)",
            name,
            (reply or {}).get("error") if isinstance(reply, dict) else "bad reply",
        )
        return None
    return reply.get("rows") or [], bool(reply.get("more"))


def continuous_range(
    transport: Any,
    segment: str,
    name: str,
    rank: int,
    first: date | int,
    last: date | int,
    timeout: float = REQUEST_TIMEOUT,
) -> list[list] | None:
    found: dict[int, list] = {}
    first_start_ms = day_start_ms(first) if isinstance(first, date) else int(first)
    earliest = None
    end = last
    for _ in range(MAX_PAGES):
        page = continuous_page(transport, segment, name, rank, first, end, timeout)
        if page is None:
            return None
        rows, more = page
        for row in rows:
            found[int(row[0])] = row
        if not more and len(rows) < CONTINUOUS_ROWS:
            return [found[minute] for minute in sorted(found)]
        reached = min((int(row[0]) for row in rows), default=None)
        if reached is None or (earliest is not None and reached >= earliest):
            break
        earliest = reached
        end = earliest - 1
        if end < first_start_ms:
            return [found[minute] for minute in sorted(found)]
    log.warning("Continuous futures for %s came back incomplete from the history service", name)
    return None


def daily(
    transport: Any,
    end: date,
    *,
    key: str | None = None,
    underlying: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
) -> tuple[pl.DataFrame | None, str | None]:
    payload = daily_request(end, key=key, underlying=underlying)
    try:
        reply = decode_daily(transport.request_bytes(HISTORY_DAILY, payload, timeout))
    except Exception as exc:
        return None, str(exc) or type(exc).__name__
    if not isinstance(reply, dict) or not reply.get("ok"):
        return None, str((reply or {}).get("error") if isinstance(reply, dict) else "bad reply") or "refused"
    if reply.get("key") is None:
        return None, None
    rows = [
        (date.fromisoformat(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), int(row[5] or 0))
        for row in reply.get("rows") or []
    ]
    import polars as pl

    schema = {name: getattr(pl, kind) for name, kind in DAILY_TYPES.items()}
    frame = pl.DataFrame(rows, schema=schema, orient="row").sort("date").unique("date", keep="last")
    return frame.sort("date"), None


def _read(path: Path, keys: list[str], fields: tuple[str, ...]) -> dict[str, list[tuple]]:
    if not keys or not path.is_file():
        return {}
    import polars as pl

    try:
        frame = (
            pl.scan_parquet(path)
            .filter(pl.col("key").is_in(keys))
            .select(
                pl.col("key"),
                pl.col("minute").dt.epoch("ms").alias("ms"),
                *[pl.col(name).cast(pl.Float64) for name in fields],
            )
            .sort("key", "ms")
            .collect()
        )
    except (OSError, pl.exceptions.PolarsError):
        return {}
    out: dict[str, list[tuple]] = {}
    for row in frame.iter_rows():
        out.setdefault(row[0], []).append(row[1:])
    return out


def candles(data_dir: Path | str, day: date, keys: Iterable[str]) -> dict[str, list[tuple]]:
    path = Path(data_dir) / "candles" / "1m" / f"{day.isoformat()}.parquet"
    return _read(path, sorted(set(keys)), CANDLE_FIELDS)


def greeks(data_dir: Path | str, day: date, keys: Iterable[str]) -> dict[str, list[tuple]]:
    path = Path(data_dir) / "greeks" / "1m" / f"{day.isoformat()}.parquet"
    return _read(path, sorted(set(keys)), GREEK_FIELDS)
