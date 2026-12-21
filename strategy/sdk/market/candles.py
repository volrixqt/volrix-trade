from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import numpy as np

MIDNIGHT = dt.time(0, 0)
NSE_ORIGIN = dt.time(9, 15)
MCX_ORIGIN = dt.time(9, 0)
DELTA_ORIGIN = dt.time(5, 30)
DELTA_ORIGIN_MINUTES = 330
DAY_MINUTES = 1440
MINUTE_US = 60_000_000
MINUTE_TICKS = {"ns": 60_000_000_000, "us": MINUTE_US, "ms": 60_000}
EPOCH_DAY = dt.date(1970, 1, 1)


def minute_of_day(moment: dt.datetime) -> int:
    return moment.hour * 60 + moment.minute


def bucket_start(moment: dt.datetime, timeframe: int, origin: dt.time, wraps: bool = False) -> dt.datetime:
    base = origin.hour * 60 + origin.minute
    if wraps:
        shifted = moment - dt.timedelta(minutes=base)
        start = minute_of_day(shifted) // timeframe * timeframe
        return dt.datetime.combine(shifted.date(), MIDNIGHT) + dt.timedelta(minutes=start + base)
    start = (minute_of_day(moment) - base) // timeframe * timeframe + base
    return dt.datetime.combine(moment.date(), MIDNIGHT) + dt.timedelta(minutes=start)


def delta_day_minute(moment: dt.datetime) -> int:
    return (minute_of_day(moment) - DELTA_ORIGIN_MINUTES) % DAY_MINUTES


def delta_closes(moment: dt.datetime, timeframe: int) -> bool:
    return (delta_day_minute(moment) + 1) % max(1, int(timeframe)) == 0


def delta_starts(moment: dt.datetime, timeframe: int) -> bool:
    return delta_day_minute(moment) % max(1, int(timeframe)) == 0


def delta_stamp(moment: dt.datetime, timeframe: int) -> bool:
    return delta_closes(moment, timeframe) or delta_day_minute(moment) == DAY_MINUTES - 1


def _ticks(stamps: np.ndarray) -> tuple[np.ndarray, int]:
    unit = np.datetime_data(stamps.dtype)[0]
    return stamps.view("i8"), MINUTE_TICKS.get(unit, MINUTE_US)


def _buckets(ticks: np.ndarray, tick: int, timeframe: int, origins, wraps: bool) -> np.ndarray:
    span = DAY_MINUTES * tick
    if wraps:
        shift = DELTA_ORIGIN_MINUTES * tick
        shifted = ticks - shift
        starts = shifted // span * span
        minute = (shifted - starts) // tick
        return starts + minute // timeframe * timeframe * tick + shift
    starts = ticks // span * span
    days, inverse = np.unique(starts, return_inverse=True)
    bases = np.array(
        [
            (lambda origin: origin.hour * 60 + origin.minute)(origins(EPOCH_DAY + dt.timedelta(days=int(day // span))))
            for day in days.tolist()
        ],
        dtype=np.int64,
    )
    base = bases[inverse.reshape(-1)]
    minute = (ticks - starts) // tick
    return starts + ((minute - base) // timeframe * timeframe + base) * tick


def _groups(buckets: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if buckets.size < 2 or bool(np.all(buckets[1:] >= buckets[:-1])):
        starts = np.flatnonzero(np.r_[True, buckets[1:] != buckets[:-1]])
        return np.arange(buckets.size), starts, buckets[starts]
    keys, first, inverse = np.unique(buckets, return_index=True, return_inverse=True)
    rank = np.empty(keys.size, dtype=np.int64)
    rank[np.argsort(first, kind="stable")] = np.arange(keys.size)
    group_of_row = rank[inverse.reshape(-1)]
    order = np.argsort(group_of_row, kind="stable")
    starts = np.flatnonzero(np.r_[True, group_of_row[order][1:] != group_of_row[order][:-1]])
    return order, starts, buckets[order][starts]


def _sum(values: np.ndarray, starts: np.ndarray, complete: bool) -> np.ndarray:
    total = np.add.reduceat(values, starts)
    if complete and values.dtype.kind == "f":
        missing = np.add.reduceat(np.isnan(values).astype(np.int64), starts) > 0
        if missing.any():
            total = total.copy()
            total[missing] = np.nan
    return total


def _edge(values: np.ndarray, starts: np.ndarray, ends: np.ndarray, last: bool) -> np.ndarray:
    picked = values[ends if last else starts]
    if values.dtype.kind != "f":
        return picked
    missing = np.isnan(picked)
    if not missing.any():
        return picked
    valid = np.flatnonzero(~np.isnan(values))
    if not valid.size:
        return picked
    if last:
        at = np.searchsorted(valid, ends, side="right") - 1
        inside = (at >= 0) & (valid[at.clip(min=0)] >= starts)
    else:
        at = np.searchsorted(valid, starts)
        inside = (at < valid.size) & (valid[at.clip(max=valid.size - 1)] <= ends)
    chosen = missing & inside
    picked[chosen] = values[valid[at[chosen]]]
    return picked


def resample(
    frame: dict[str, np.ndarray],
    timeframe: int,
    origins: Callable[[dt.date], dt.time],
    *,
    wraps: bool = False,
    complete: bool = False,
) -> dict[str, np.ndarray]:
    stamps = frame["datetime"]
    if not len(stamps):
        return frame
    if len(stamps) > 1 and bool(np.any(stamps[1:] < stamps[:-1])):
        order = np.argsort(stamps, kind="stable")
        frame = {name: values[order] for name, values in frame.items()}
        stamps = frame["datetime"]
    ticks, tick = _ticks(stamps)
    order, starts, keys = _groups(_buckets(ticks, tick, int(timeframe), origins, wraps))
    ends = np.r_[starts[1:], order.size] - 1
    sorted_frame = {name: values[order] for name, values in frame.items()}
    out: dict[str, np.ndarray] = {}
    for name, values in sorted_frame.items():
        if name == "datetime":
            out[name] = keys.astype(np.int64).view(stamps.dtype)
        elif name in ("open", "close") and not complete:
            out[name] = _edge(values, starts, ends, name == "close")
        elif name == "open":
            out[name] = values[starts]
        elif name == "high":
            out[name] = np.fmax.reduceat(values, starts)
        elif name == "low":
            out[name] = np.fmin.reduceat(values, starts)
        elif name == "volume":
            out[name] = _sum(values, starts, complete)
        else:
            out[name] = values[ends]
    if complete:
        kept = (ends - starts + 1) == int(timeframe)
        if not kept.all():
            out = {name: values[kept] for name, values in out.items()}
    return out


def stamp_close(
    candles: dict[str, np.ndarray],
    minutes: np.ndarray,
    timeframe: int,
    session_end: Callable[[dt.date], dt.time | None],
    day_start: dt.time = MIDNIGHT,
) -> dict[str, np.ndarray]:
    if not len(candles["datetime"]):
        return candles
    dtype = candles["datetime"].dtype
    opens, tick = _ticks(candles["datetime"])
    span = DAY_MINUTES * tick
    shift = minute_of_day(day_start) * tick
    closes = opens + (timeframe - 1) * tick
    days = (opens - shift) // span
    seen = np.sort(np.asarray(minutes).astype(dtype).view("i8"))
    finals = np.flatnonzero(np.append(np.diff(days) != 0, True))
    final_days = days[finals]
    bound = np.minimum(closes[finals], final_days * span + shift + span - tick)
    reached = seen[(np.searchsorted(seen, bound, side="right") - 1).clip(min=0)]
    stamped = closes.copy()
    early = np.flatnonzero(reached < closes[finals])
    for row, day, data_end in zip(
        finals[early].tolist(), final_days[early].tolist(), reached[early].tolist(), strict=True
    ):
        end = session_end(EPOCH_DAY + dt.timedelta(days=day))
        last_minute = (DAY_MINUTES if end is None else minute_of_day(end)) - 1
        scheduled = day * span + shift + last_minute * tick
        stamped[row] = max(int(opens[row]), min(int(closes[row]), max(scheduled, data_end)))
    return {**candles, "datetime": stamped.view(dtype)}


def close_stamps(
    minutes: list[dt.datetime], timeframe: int, origin: dt.time
) -> tuple[list[dt.datetime], list[dt.datetime]]:
    if timeframe <= 1:
        return list(minutes), list(minutes)
    starts = list(dict.fromkeys(bucket_start(m, timeframe, origin) for m in minutes))
    if not starts:
        return [], []
    shift = dt.timedelta(minutes=timeframe - 1)
    closes = [m + shift for m in starts]
    closes[-1] = max(starts[-1], min(closes[-1], minutes[-1]))
    return starts, closes


__all__ = [
    "DELTA_ORIGIN",
    "DELTA_ORIGIN_MINUTES",
    "MCX_ORIGIN",
    "NSE_ORIGIN",
    "bucket_start",
    "close_stamps",
    "delta_closes",
    "delta_stamp",
    "delta_starts",
    "resample",
    "stamp_close",
]
