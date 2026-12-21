import datetime

import numpy as np


def accumulate_vwap(source, volume, session_starts):
    out_vwap = np.empty(len(source), dtype=np.float64)
    out_stdev = np.empty(len(source), dtype=np.float64)
    edges = np.unique(np.r_[0, np.flatnonzero(session_starts), len(source)])
    for first, stop in zip(edges[:-1], edges[1:], strict=True):
        p, v = source[first:stop], volume[first:stop]
        pv = np.cumsum(p * v)
        vv = np.cumsum(v)
        p2v = np.cumsum(p * p * v)
        positive = vv > 0
        vw = p.copy()
        np.divide(pv, vv, out=vw, where=positive)
        variance = np.zeros_like(vw)
        np.divide(p2v, vv, out=variance, where=positive)
        variance -= vw * vw
        stdev = np.zeros_like(vw)
        np.sqrt(variance, out=stdev, where=positive & (variance > 0))
        out_vwap[first:stop] = vw
        out_stdev[first:stop] = stdev
    return out_vwap, out_stdev


def compute_source(high, low, close, open_arr=None, source="hlc3"):
    s = source.lower()
    if s == "hlc3":
        return (high + low + close) / 3.0
    if s == "hl2":
        return (high + low) / 2.0
    if s == "ohlc4":
        if open_arr is None:
            raise ValueError("open_arr is required for source='ohlc4'")
        return (open_arr + high + low + close) / 4.0
    if s == "close":
        return close.copy()
    raise ValueError(f"Unknown source '{source}'. Choose: hlc3, hl2, ohlc4, close")


def detect_session_starts(datetime_arr, session="daily"):
    n = len(datetime_arr)
    if n == 0:
        return np.array([], dtype=bool)
    stamps = np.asarray(datetime_arr, dtype="datetime64[ns]")
    s = session.lower()
    if s == "daily":
        units = stamps.astype("datetime64[D]")
    elif s == "weekly":
        days = stamps.astype("datetime64[D]").astype(np.int64)
        dow = (days - 4) % 7
        units = (days - dow) // 7
    elif s == "monthly":
        units = stamps.astype("datetime64[M]")
    elif s == "quarterly":
        units = stamps.astype("datetime64[M]").astype(np.int64) // 3
    elif s == "yearly":
        units = stamps.astype("datetime64[Y]")
    else:
        raise ValueError(f"Unknown session '{session}'. Choose: daily, weekly, monthly, quarterly, yearly")
    starts = np.empty(n, dtype=bool)
    starts[0] = True
    starts[1:] = units[1:] != units[:-1]
    return starts


def vwap(high, low, close, volume, datetime_arr, source="hlc3", session="daily", open_arr=None):
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    volume = np.asarray(volume, dtype=np.float64)
    if datetime_arr is None or len(datetime_arr) == 0:
        raise ValueError("datetime_arr is required. Pass the timestamp column aligned with price data.")
    n = len(close)
    if not (len(high) == len(low) == len(volume) == len(datetime_arr) == n):
        raise ValueError("All input arrays must have the same length.")
    if np.sum(volume) == 0:
        raise ValueError("Total volume is zero — cannot compute VWAP.")
    src = compute_source(high, low, close, open_arr=open_arr, source=source)
    starts = detect_session_starts(datetime_arr, session=session)
    return accumulate_vwap(src, volume, starts)


def numpy_datetimes(frame):
    stamps = np.asarray(frame["datetime"])
    return stamps if stamps.ndim == 1 and stamps.dtype.kind == "M" else None


def _plain_date(value):
    return isinstance(value, datetime.date) and not isinstance(value, datetime.datetime)


def _strictly_rising(stamps):
    return len(stamps) > 0 and not np.isnat(stamps).any() and bool((stamps[1:] > stamps[:-1]).all())


def _take(frame, keys, rows):
    return {key: np.asarray(frame[key])[rows] for key in keys}


def previous_session_columns(frame, current_day, previous_days=1):
    stamps = numpy_datetimes(frame)
    if stamps is None or not _strictly_rising(stamps):
        return None
    if not _plain_date(current_day) or not isinstance(previous_days, (int, np.integer)):
        return None
    cutoff = np.datetime64(current_day, "D").astype(stamps.dtype)
    earlier = int(np.searchsorted(stamps, cutoff))
    if earlier == 0:
        return None
    sessions = np.unique(stamps[:earlier].astype("datetime64[D]"))
    try:
        first = sessions[-previous_days]
    except IndexError:
        first = sessions[0]
    begin = int(np.searchsorted(stamps, first.astype(stamps.dtype)))
    end = earlier + int(earlier < len(stamps) and stamps[earlier] == cutoff)
    keys = ("high", "low", "close")
    if "open" in frame:
        keys = ("open", *keys)
    return _take(frame, keys, slice(begin, end))


def _clock(text):
    hour, minute, second = ([int(part) for part in text.split(":")] + [0, 0])[:3]
    return datetime.time(hour, minute, second)


def _orb_rows(stamps, on_day, current_day, length):
    mode = length["type"]
    if mode == "candle":
        count = int(length["length"])
        if count <= 0:
            raise Exception("length must be greater than 0 for candle ORB.")
        return np.flatnonzero(on_day)[:count]
    if mode != "custom":
        raise Exception("Invalid ORB length type.")
    opens, closes = (
        np.datetime64(datetime.datetime.combine(current_day, _clock(length[key])))
        for key in ("startpt", "endpt")
    )
    return np.flatnonzero(on_day & (stamps >= opens) & (stamps <= closes))


def orb_columns(frame, current_day, length):
    stamps = numpy_datetimes(frame)
    if stamps is None or not _plain_date(current_day):
        return None
    on_day = stamps.astype("datetime64[D]") == np.datetime64(current_day, "D")
    if not on_day.any():
        raise Exception("currentDay not found for ORB_np Indicator.")
    rows = _orb_rows(stamps, on_day, current_day, length)
    if len(rows) == 0:
        raise Exception("No data found for selected ORB range.")
    return _take(frame, ("open", "high", "low", "close"), rows)


def cpr_levels(columns):
    high, low = max(columns["high"].tolist()), min(columns["low"].tolist())
    last_close = columns["close"][-1]
    span = high - low
    pivot = (high + low + last_close) / 3
    middle = (high + low) / 2
    mirror = (pivot - middle) + pivot
    upper, lower = max(mirror, middle), min(mirror, middle)
    doubled = 2 * pivot
    r1, r2, r3 = doubled - low, pivot + span, high + 2 * (pivot - low)
    s1, s2, s3 = doubled - high, pivot - span, low - 2 * (high - pivot)
    levels = {"PP": pivot, "BC": lower, "TC": upper}
    levels.update(zip(("R1", "R2", "R3", "R4"), (r1, r2, r3, r3 + (r2 - r1)), strict=True))
    levels.update(zip(("S1", "S2", "S3", "S4"), (s1, s2, s3, s3 - (s1 - s2)), strict=True))
    return levels


def _dates(data):
    import pandas as pd

    if isinstance(data, pd.DataFrame) and isinstance(data.index, pd.DatetimeIndex):
        stamps = data.index
    else:
        column = next((name for name in ("datetime", "date") if name in data), None)
        if column is None:
            raise ValueError("Pivot data requires a datetime or date column")
        stamps = pd.to_datetime(np.asarray(data[column]))
    if pd.isna(stamps).any():
        raise ValueError("Pivot data contains invalid dates")
    return np.asarray(stamps.date)


def _pivot_prices(frame, daily_frame):
    try:
        return tuple(
            np.asarray(data[key], dtype=np.float64)
            for data, key in ((frame, "high"), (frame, "low"), (daily_frame, "close"))
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Pivots require numeric intraday high/low and daily close") from exc


def pivot_columns_with_daily_close(frame, current_day, daily_frame):
    import pandas as pd

    if callable(daily_frame):
        daily_frame = daily_frame()
    if daily_frame is None:
        raise LookupError("Daily close data is unavailable for this instrument")
    intraday_dates = _dates(frame)
    earlier = intraday_dates[intraday_dates < pd.Timestamp(current_day).date()]
    if len(earlier) == 0:
        raise LookupError("No previous trading session available for pivots")
    session = max(earlier)
    daily_dates = _dates(daily_frame)
    daily_row = daily_dates == session
    if np.count_nonzero(daily_row) != 1:
        raise LookupError(f"Expected exactly one daily close for pivot session {session}")
    high, low, close = _pivot_prices(frame, daily_frame)
    expected = (intraday_dates.shape, intraday_dates.shape, daily_dates.shape)
    if (high.shape, low.shape, close.shape) != expected:
        raise ValueError("Pivot columns must be one-dimensional and date-aligned")
    in_session = intraday_dates == session
    picked = {"high": high[in_session], "low": low[in_session], "close": close[daily_row]}
    if not all(np.isfinite(values).all() for values in picked.values()):
        raise ValueError("Previous-session pivot prices must be finite")
    if (picked["high"] < picked["low"]).any():
        raise ValueError("Pivot high must be greater than or equal to low")
    return picked


SESSION_INDEX_KEYS = ("day", "minute", "day_start", "bar")


def _minute_of_day(value):
    if not isinstance(value, str):
        return value.hour * 60 + value.minute
    hour, minute = value.split(":")[:2]
    return int(hour) * 60 + int(minute)


def _yyyymmdd(days):
    months = days.astype("datetime64[M]")
    year = months.astype("datetime64[Y]").astype(np.int64) + 1970
    month = months.astype(np.int64) % 12 + 1
    day = (days - months).astype(np.int64) + 1
    return year * 10000 + month * 100 + day


def session_index_columns(datetimes, session_open):
    stamps = np.asarray(datetimes)
    if stamps.ndim != 1 or stamps.dtype.kind != "M":
        raise TypeError("session_index needs the candle 'datetime' array (numpy datetime64)")
    size = len(stamps)
    if size == 0:
        return {key: np.empty(0, dtype=np.int64) for key in SESSION_INDEX_KEYS}
    minutes = stamps.astype("datetime64[m]")
    days = minutes.astype("datetime64[D]")
    first_rows = np.flatnonzero(np.r_[True, days[1:] != days[:-1]])
    run = np.repeat(np.arange(len(first_rows)), np.diff(np.r_[first_rows, size]))
    session_days = days[first_rows]
    open_minutes = np.array(
        [_minute_of_day(session_open(day)) for day in session_days.astype(object)], dtype=np.int64
    )
    day_start = first_rows[run].astype(np.int64)
    return {
        "day": _yyyymmdd(session_days)[run],
        "minute": (minutes - days).astype(np.int64) - open_minutes[run],
        "day_start": day_start,
        "bar": np.arange(size, dtype=np.int64) - day_start,
    }
