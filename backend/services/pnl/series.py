from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta

from core.scheduling.market_calendar import IST

INTERVALS: dict[str, int | None] = {
    "1m": 1,
    "3m": 3,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "1d": None,
}
MAX_BARS = 20_000

Key = tuple[int, int]


class TooManyBars(ValueError):
    pass


@dataclass(frozen=True)
class Row:
    key: Key
    day: date
    minute: datetime
    booked: float
    open: float | None
    total: float | None
    open_legs: int
    day_booked: float | None = None
    day_open: float | None = None


@dataclass
class Minute:
    at: datetime
    day: date
    total: float
    booked: float
    open: float
    open_legs: int
    stale: bool


@dataclass
class _Held:
    total: float
    booked: float
    open: float
    open_legs: int
    stale: bool
    stored: float = 0.0
    carried: float = 0.0


Carry = dict[Key, _Held]
Before = dict[tuple[Key, date], float]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _order(row: Row) -> tuple:
    return (row.day, _utc(row.minute), row.key)


class _Walk:
    """Follows every position's P&L from entry. With daily, each day's points hold only what that day made: a
    position from an earlier day counts from the previous close. Rows recorded without those amounts count from the
    last total of the day before."""

    def __init__(self, digits: int, carry: Carry | None, daily: Before | None = None) -> None:
        self.digits = digits
        self.daily = daily
        self.shown: dict[Key, _Held] = {}
        self.base: dict[Key, tuple[float, float]] = {}
        self.last: dict[Key, _Held] = dict(carry or {})
        self.held: dict[Key, _Held] = {}
        self.seen: set[Key] = set()
        self.day: date | None = None

    def start(self, day: date) -> None:
        self.day = day
        self.seen = set()
        self.held = {key: value for key, value in self.last.items() if value.open_legs > 0}
        self.base = {key: (value.total, value.booked) for key, value in self.held.items()}
        self.shown = {key: self._of_day(key, value) for key, value in self.held.items()}

    def _of_day(self, key: Key, held: _Held, row: Row | None = None) -> _Held:
        if self.daily is None:
            return held
        total_before, booked_before = self.base.get(key, (0.0, 0.0))
        total = held.total - total_before
        if not held.open_legs:
            booked = total
        elif row is not None and row.day_booked is not None:
            booked = float(row.day_booked)
        else:
            booked = held.booked - booked_before
        return replace(held, total=total, booked=booked, open=total - booked)

    def take(self, row: Row) -> None:
        stored = float(row.booked or 0.0)
        before = self.last.get(row.key)
        if row.key in self.seen:
            carried = before.carried if before is not None else 0.0
        elif before is not None and before.open_legs > 0:
            carried = before.carried + before.stored - stored
        else:
            carried = 0.0
            before = None
        made = self.daily.get((row.key, row.day)) if self.daily else None
        if made is not None and row.key not in self.seen:
            self.base[row.key] = (made + carried, self.base.get(row.key, (0.0, 0.0))[1])
        self.seen.add(row.key)
        booked = stored + carried
        legs = int(row.open_legs or 0)
        if row.total is None:
            total = before.total if before is not None else booked
            held = _Held(total, booked, total - booked, legs, True, stored, carried)
        else:
            opened = float(row.open) if row.open is not None else float(row.total) - stored
            held = _Held(booked + opened, booked, opened, legs, False, stored, carried)
        self.held[row.key] = held
        self.last[row.key] = held
        self.shown[row.key] = self._of_day(row.key, held, row)

    def point(self, at: datetime) -> Minute | None:
        if self.day is None or not self.held:
            return None
        values = self.shown.values()
        return Minute(
            at=at,
            day=self.day,
            total=round(sum(v.total for v in values), self.digits),
            booked=round(sum(v.booked for v in values), self.digits),
            open=round(sum(v.open for v in values), self.digits),
            open_legs=sum(v.open_legs for v in values),
            stale=any(v.stale for v in values),
        )


def _before(rows: list[Row]) -> Before:
    """What each position made before each day, from the day's last row that knows it, because a corrected close
    counts for the whole day."""
    out: Before = {}
    for row in rows:
        if row.total is not None and row.day_booked is not None and row.day_open is not None:
            out[(row.key, row.day)] = float(row.total) - row.day_booked - row.day_open
    return out


def minutes(
    rows: Iterable[Row], digits: int = 2, carry: Carry | None = None, daily: bool = False
) -> list[Minute]:
    rows = sorted(rows, key=_order)
    walk = _Walk(digits, carry, _before(rows) if daily else None)
    out: list[Minute] = []
    current: datetime | None = None

    def emit() -> None:
        if current is None:
            return
        found = walk.point(current)
        if found is not None:
            out.append(found)

    for row in rows:
        at = _utc(row.minute)
        if row.day != walk.day:
            emit()
            walk.start(row.day)
            current = at
        elif at != current:
            emit()
            current = at
        walk.take(row)
    emit()
    return out


def carried(rows: Iterable[Row], carry: Carry | None = None) -> Carry:
    walk = _Walk(8, carry)
    for row in sorted(rows, key=_order):
        if row.day != walk.day:
            walk.start(row.day)
        walk.take(row)
    return {key: value for key, value in walk.last.items() if value.open_legs > 0}


def settled(rows: Iterable[Row]) -> bool:
    closes: dict[tuple[Key, date], Row] = {}
    for row in sorted(rows, key=_order):
        closes[(row.key, row.day)] = row
    flat: dict[Key, bool] = {}
    for (key, _), row in closes.items():
        flat[key] = flat.get(key, False) or int(row.open_legs or 0) == 0
    return all(flat.values())


def since(points: list[Minute], start: datetime, end: datetime | None, digits: int = 2) -> list[Minute]:
    first = _utc(start).replace(second=0, microsecond=0)
    last = _utc(end) if end is not None else None
    day = first.astimezone(IST).date()
    base: Minute | None = None
    for point in points:
        if point.day == day and point.at < first:
            base = point
    out: list[Minute] = []
    previous: Minute | None = None
    for point in points:
        if previous is not None and point.day > day and point.day != previous.day and previous.open_legs == 0:
            base = None
        previous = point
        if point.at < first or (last is not None and point.at > last):
            continue
        if base is not None:
            point = replace(
                point,
                total=round(point.total - base.total, digits),
                booked=round(point.booked - base.booked, digits),
                open=round(point.open - base.open, digits),
            )
        out.append(point)
    return out


def bucket_start(at: datetime, size: int) -> datetime:
    local = _utc(at).astimezone(IST)
    midnight = datetime.combine(local.date(), time(0), tzinfo=IST)
    offset = int((local - midnight).total_seconds() // 60) // size * size
    return (midnight + timedelta(minutes=offset)).astimezone(UTC)


def _bar(at: datetime, day: date, group: list[Minute]) -> dict:
    last = group[-1]
    totals = [m.total for m in group]
    return {
        "at": at,
        "day": day,
        "open": group[0].total,
        "high": max(totals),
        "low": min(totals),
        "close": last.total,
        "booked": last.booked,
        "open_pnl": last.open,
        "open_legs": last.open_legs,
        "stale": any(m.stale for m in group),
        "filled": False,
    }


def _flat(at: datetime, before: dict) -> dict:
    close = before["close"]
    return {
        **before,
        "at": at,
        "open": close,
        "high": close,
        "low": close,
        "stale": before["stale"],
        "filled": True,
    }


def resample(points: list[Minute], interval: str) -> list[dict]:
    if interval not in INTERVALS:
        raise ValueError(f"Unknown interval {interval!r}")
    size = INTERVALS[interval]
    groups: list[tuple[datetime, date, list[Minute]]] = []
    for point in points:
        start = point.at if size is None else bucket_start(point.at, size)
        if groups and groups[-1][1] == point.day and (size is None or groups[-1][0] == start):
            groups[-1][2].append(point)
        else:
            groups.append((start, point.day, [point]))
    bars: list[dict] = []
    step = timedelta(minutes=size) if size is not None else None
    for start, day, group in groups:
        bar = _bar(start, day, group)
        if step is not None and bars and bars[-1]["day"] == day:
            gap = bars[-1]["at"] + step
            while gap < start:
                bars.append(_flat(gap, bars[-1]))
                if len(bars) > MAX_BARS:
                    raise TooManyBars(MAX_BARS)
                gap += step
        bars.append(bar)
        if len(bars) > MAX_BARS:
            raise TooManyBars(MAX_BARS)
    return bars


def days(bars: list[dict]) -> list[dict]:
    out: list[dict] = []
    index: dict[date, dict] = {}
    for position, bar in enumerate(bars):
        found = index.get(bar["day"])
        if found is None:
            found = {
                "day": bar["day"],
                "at": bar["at"],
                "index": position,
                "bars": 0,
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
            }
            index[bar["day"]] = found
            out.append(found)
        found["bars"] += 1
        found["high"] = max(found["high"], bar["high"])
        found["low"] = min(found["low"], bar["low"])
        found["close"] = bar["close"]
    return out


def window(bars: list[dict], start: datetime | None, end: datetime | None, interval: str) -> list[dict]:
    size = INTERVALS[interval]
    if start is not None and size is not None:
        start = bucket_start(start, size)
    out = []
    for bar in bars:
        if size is None:
            if start is not None and bar["day"] < _utc(start).astimezone(IST).date():
                continue
            if end is not None and bar["day"] > _utc(end).astimezone(IST).date():
                continue
        else:
            if start is not None and bar["at"] < _utc(start):
                continue
            if end is not None and bar["at"] > _utc(end):
                continue
        out.append(bar)
    return out


def spark(points: list[Minute], interval: str = "5m") -> list[float]:
    return [bar["close"] for bar in resample(points, interval)]


def prices(candles: Iterable[tuple[datetime, float]], interval: str) -> list[dict]:
    if interval not in INTERVALS:
        raise ValueError(f"Unknown interval {interval!r}")
    size = INTERVALS[interval]
    out: dict[tuple, dict] = {}
    for at, close in sorted(candles, key=lambda item: item[0]):
        moment = _utc(at)
        day = moment.astimezone(IST).date()
        start = bucket_start(moment, size) if size is not None else None
        found = out.get((day, start))
        if found is None:
            out[(day, start)] = {"at": start or moment, "day": day, "close": close}
        else:
            found["close"] = close
    return list(out.values())
