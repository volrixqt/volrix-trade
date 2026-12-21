from bisect import bisect_left, bisect_right
from itertools import repeat
from math import isnan
from struct import Struct

import numpy as np

_FLOAT = Struct("=d")
_UNSIGNED = Struct("=Q")
_UINT64_MAX = (1 << 64) - 1
MISSING, FLOAT, NEGATIVE = 1, 2, 3
_PRICES = ("open", "high", "low", "close")
_CANDLES = np.dtype(
    [
        *((name, "f8") for name in _PRICES),
        ("volume", "u8"),
        ("oi", "u8"),
        ("flags", "u1"),
    ]
)


def _pack_count(value):
    if value is None:
        return 0, MISSING
    if isinstance(value, int):
        return (value, 0) if value >= 0 else (value & _UINT64_MAX, NEGATIVE)
    return _UNSIGNED.unpack(_FLOAT.pack(value))[0], FLOAT


def _unpack_count(value, kind):
    if kind == 0:
        return value
    if kind == MISSING:
        return None
    if kind == FLOAT:
        return _FLOAT.unpack(_UNSIGNED.pack(value))[0]
    return value - (1 << 64)


class _Series:
    __slots__ = (
        "_minutes",
        "_minute_view",
        "_values",
        "_dtype",
        "_size",
        "_last",
        "checked",
        "complete",
        "revision",
    )

    def __init__(self, width: int):
        self._init(np.dtype(("f8", width)))

    def _init(self, dtype):
        self._dtype = dtype
        self._minutes = np.empty(0, dtype=np.int64)
        self._minute_view = memoryview(self._minutes)
        self._values = np.empty(0, dtype=dtype)
        self._size = 0
        self._last = -1
        self.checked = None
        self.complete = False
        self.revision = 0

    def __len__(self) -> int:
        return self._size

    def reserve(self, capacity: int) -> None:
        if capacity <= len(self._minutes):
            return
        minutes = np.empty(capacity, dtype=np.int64)
        values = np.empty(capacity, dtype=self._dtype)
        minutes[: self._size] = self._minutes[: self._size]
        values[: self._size] = self._values[: self._size]
        self._minutes, self._values = minutes, values
        self._minute_view = memoryview(minutes)

    def put(self, ms: int, row: tuple) -> None:
        size = self._size
        if not size or ms > self._last:
            index = size
        elif ms == self._last:
            index = size - 1
        else:
            index = self._left(ms)
        if index < size and self._minute_view[index] == ms:
            before = self._values[index].tobytes()
            self._values[index] = row
            if self._values[index].tobytes() != before:
                self.revision += 1
            return
        if size == len(self._minutes):
            self.reserve(max(8, size + size // 2))
        if index < size:
            converted = np.empty(1, dtype=self._dtype)
            converted[0] = row
            self._minutes[index + 1 : size + 1] = self._minutes[index:size]
            self._values[index + 1 : size + 1] = self._values[index:size]
            row = converted[0]
            self.revision += 1
        self._minutes[index] = ms
        self._values[index] = row
        self._size = size + 1
        if index == size:
            self._last = ms

    def last(self) -> int:
        return self._last

    def minutes(self) -> np.ndarray:
        return self._minutes[: self._size]

    def _left(self, ms: int) -> int:
        return bisect_left(self._minute_view, ms, 0, self._size)

    def _index(self, ms: int, exact: bool) -> int:
        if ms >= self._last:
            return self._size - 1 if not exact or ms == self._last else -1
        index = self._left(ms)
        if index < self._size and self._minute_view[index] == ms:
            return index
        return -1 if exact else index - 1

    def __contains__(self, ms: int) -> bool:
        return self._index(ms, exact=True) >= 0

    def at_or_before(self, ms: int) -> int | None:
        if ms >= self._last:
            return self._last if self._size else None
        index = bisect_right(self._minute_view, ms, 0, self._size)
        return self._minute_view[index - 1] if index else None

    def _row(self, index: int) -> tuple:
        return tuple(self._values[index].tolist())

    def row_at(self, ms: int, *, exact: bool = True) -> tuple | None:
        index = self._index(ms, exact)
        return self._row(index) if index >= 0 else None

    def rows_at(self, minutes: np.ndarray):
        if not self._size:
            return repeat(None, len(minutes))
        positions = np.minimum(self.minutes().searchsorted(minutes), self._size - 1)
        hits = self._minutes[positions] == minutes
        return (self._row(i) if hit else None for i, hit in zip(positions, hits, strict=True))

    def row_with_minute(self, ms: int, *, exact: bool = True) -> tuple[int, tuple] | None:
        index = self._index(ms, exact)
        if index < 0:
            return None
        minute = self._minute_view[index]
        return minute, self._row(index)

    def between(self, start: int, end: int) -> list[tuple[int, tuple]]:
        left = self._left(start)
        right = self._index(end, exact=False) + 1
        return [(self._minute_view[i], self._row(i)) for i in range(left, right)]

    def field_at(self, ms: int, field: int, *, exact: bool = True) -> float | None:
        index = self._index(ms, exact)
        return float(self._values[index, field]) if index >= 0 else None


class _CandleSeries(_Series):
    __slots__ = ()

    def __init__(self):
        self._init(_CANDLES)

    def put(self, ms: int, row: tuple) -> None:
        prices = row[:4]
        volume, volume_kind = _pack_count(row[4])
        oi, oi_kind = _pack_count(row[5])
        missing = 0
        if None in prices:
            missing = sum(1 << i for i, value in enumerate(prices) if value is None)
        super().put(ms, (*prices, volume, oi, (missing << 4) | (oi_kind << 2) | volume_kind))

    def _row(self, index: int) -> tuple:
        values = self._values[index].item()
        prices = values[:4]
        volume, oi, flags = values[4:]
        if flags >> 4:
            prices = [None if flags & (16 << i) else value for i, value in enumerate(prices)]
        return (*prices, _unpack_count(volume, flags & 3), _unpack_count(oi, (flags >> 2) & 3))

    def field_at(self, ms: int, field: int, *, exact: bool = True) -> float | int | None:
        index = self._index(ms, exact)
        if index < 0:
            return None
        if field < 4:
            value = float(self._values[_PRICES[field]][index])
            return None if isnan(value) and int(self._values["flags"][index]) & (16 << field) else value
        row = self._values[index]
        offset = 2 * (field - 4)
        return _unpack_count(int(row[field]), (int(row["flags"]) >> offset) & 3)

    def columns(self, positions, *, missing_oi: float) -> tuple[np.ndarray, ...]:
        rows = self._values[: self._size][positions]
        flags = rows["flags"]
        counts = []
        for name, offset, missing in (("volume", 0, np.nan), ("oi", 2, missing_oi)):
            kinds = (flags >> offset) & 3
            raw = rows[name]
            values = raw.astype(np.float64)
            values[kinds == MISSING] = missing
            floating = kinds == FLOAT
            values[floating] = raw.view(np.float64)[floating]
            negative = kinds == NEGATIVE
            values[negative] = raw.view(np.int64)[negative]
            counts.append(values)
        return (*(rows[name] for name in _PRICES), *counts)
