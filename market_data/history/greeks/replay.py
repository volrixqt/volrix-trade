from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

import numpy as np

from core.greeks import rules
from core.greeks.book import GREEK_NAMES, Book, ContractRow, MinuteGreeks
from core.marketdata.ticks import SEGMENT_CODES
from core.scheduling.market_calendar import IST, Calendar

DAY_MS = 86_400_000
IST_OFFSET_MS = 19_800_000
TOKEN_MASK = 0xFFFFFFFF
EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
DELTA_SETTLEMENT = time(17, 30)
OPTION_KINDS = ("CE", "PE")
SPOT_KINDS = ("INDEX", "EQ")
STRADDLE_COLUMNS = (
    "expiry",
    "minute",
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


@dataclass(frozen=True)
class HistoryContract:
    key: str
    segment: str
    name: str
    instrument_type: str
    expiry: date | None
    strike: float | None
    expiry_ms: int | None = None
    contract_value: float | None = None


def _settlement(contract: HistoryContract) -> int | None:
    if contract.expiry_ms is not None:
        return int(contract.expiry_ms)
    if contract.expiry is None:
        return None
    return int(datetime.combine(contract.expiry, DELTA_SETTLEMENT, IST).timestamp()) * 1000


def _column(bars: Mapping[str, Any], name: str, size: int) -> np.ndarray:
    values = bars.get(name)
    if values is None:
        return np.full(size, np.nan)
    return np.ma.filled(np.ma.asarray(values, dtype=np.float64), np.nan).reshape(size)


def _paise(values: np.ndarray) -> np.ndarray:
    return np.round(values * 100)


def listed(contracts: Sequence[HistoryContract], traded: np.ndarray, day: date) -> list[int]:
    found = set(traded.tolist())
    chains = {
        contracts[at].expiry
        for at in found
        if contracts[at].instrument_type in OPTION_KINDS and contracts[at].expiry is not None
    }
    found.update(
        at
        for at, contract in enumerate(contracts)
        if contract.instrument_type in OPTION_KINDS
        and contract.expiry is not None
        and contract.strike is not None
        and contract.expiry >= day
        and contract.expiry in chains
    )
    return sorted(found)


def _book(
    segment: str,
    name: str,
    contracts: Sequence[HistoryContract],
    traded: np.ndarray,
    day: date,
    calendar: Calendar,
) -> Book:
    rows: list[ContractRow] = []
    spots: dict[tuple[str, str], str] = {}
    delta = segment == rules.DELTA_SEGMENT
    for at in listed(contracts, traded, day):
        contract = contracts[at]
        key = f"{segment}:{at}"
        kind = contract.instrument_type
        if kind in SPOT_KINDS:
            spots.setdefault((segment, name), key)
        elif kind == "FUT" and contract.expiry is not None:
            rows.append(ContractRow(key, segment, name, kind, contract.expiry))
        elif kind in OPTION_KINDS and contract.expiry is not None and contract.strike is not None:
            rows.append(
                ContractRow(
                    key,
                    segment,
                    name,
                    kind,
                    contract.expiry,
                    float(contract.strike),
                    _settlement(contract) if delta else None,
                    contract.contract_value if delta else None,
                )
            )
    return Book(rows, calendar, spots=spots, day=day)


def _greek_rows(results: list[MinuteGreeks]) -> dict[str, np.ndarray]:
    found = [r for r in results if len(r)]
    if not found:
        return {
            "contract": np.zeros(0, dtype=np.int32),
            "minute": np.zeros(0, dtype=np.int64),
            **{greek: np.zeros(0) for greek in GREEK_NAMES},
            "forward": np.zeros(0),
            "tte": np.zeros(0),
            "model": np.zeros(0, dtype=np.uint8),
            "source": np.zeros(0, dtype=np.uint8),
        }
    return {
        "contract": np.concatenate([r.ids & TOKEN_MASK for r in found]).astype(np.int32),
        "minute": np.concatenate([np.full(len(r), r.minute, dtype=np.int64) for r in found]),
        **{greek: np.concatenate([getattr(r.greeks, greek) for r in found]) for greek in GREEK_NAMES},
        "forward": np.concatenate([r.forward for r in found]),
        "tte": np.concatenate([r.tte for r in found]),
        "model": np.concatenate([r.model for r in found]).astype(np.uint8),
        "source": np.concatenate([r.source for r in found]).astype(np.uint8),
    }


def _straddle_rows(results: list[MinuteGreeks]) -> dict[str, np.ndarray]:
    rows = [row for result in results for row in result.straddles]
    out = {
        "expiry": np.array([row.expiry.toordinal() for row in rows], dtype=np.int64),
        "minute": np.array([row.minute for row in rows], dtype=np.int64),
    }
    for column in STRADDLE_COLUMNS[2:]:
        out[column] = np.array([getattr(row, column) for row in rows], dtype=np.float64)
    return out


def compute(
    segment: str,
    name: str,
    contracts: Sequence[HistoryContract],
    bars: Mapping[str, Any],
    calendar: Calendar,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    minute = np.asarray(bars["minute"], dtype=np.int64)
    size = minute.size
    contract = np.asarray(bars["contract"], dtype=np.int64).reshape(size)
    opens = _paise(_column(bars, "open", size))
    closes = _paise(_column(bars, "close", size))
    volumes = _column(bars, "volume", size)
    ois = _column(bars, "oi", size)
    order = np.argsort(minute, kind="stable")
    code = np.int64(SEGMENT_CODES[segment]) << 32
    day_of = (minute[order] + IST_OFFSET_MS) // DAY_MS
    day_starts = (
        np.flatnonzero(np.r_[True, day_of[1:] != day_of[:-1]]) if size else np.zeros(0, dtype=np.int64)
    )
    day_bounds = [*day_starts.tolist(), size]
    results: list[MinuteGreeks] = []
    for number, start in enumerate(day_starts.tolist()):
        rows = order[start : day_bounds[number + 1]]
        day = date.fromordinal(EPOCH_ORDINAL + int(day_of[start]))
        book = _book(segment, name, contracts, np.unique(contract[rows]), day, calendar)
        stamps = minute[rows]
        starts = np.flatnonzero(np.r_[True, stamps[1:] != stamps[:-1]])
        bounds = [*starts.tolist(), rows.size]
        for at, first in enumerate(starts.tolist()):
            mine = rows[first : bounds[at + 1]]
            results.append(
                book.process(
                    int(stamps[first]),
                    code | contract[mine],
                    opens[mine],
                    closes[mine],
                    volumes[mine],
                    ois[mine],
                )
            )
    return _greek_rows(results), _straddle_rows(results)
