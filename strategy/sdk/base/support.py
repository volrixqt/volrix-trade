from __future__ import annotations

import bisect
import datetime as dt
import math
import re
from decimal import Decimal
from functools import lru_cache
from numbers import Real

import numpy as np

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CASH_CLOSE = dt.time(15, 30)
NSE_OPEN = dt.time(9, 15)
MCX_OPEN = dt.time(9, 0)
MUHURAT_SESSIONS = {
    dt.date(2017, 10, 19): (dt.time(18, 30), dt.time(19, 30)),
    dt.date(2018, 11, 7): (dt.time(17, 30), dt.time(18, 30)),
    dt.date(2019, 10, 27): (dt.time(18, 15), dt.time(19, 15)),
    dt.date(2020, 11, 14): (dt.time(18, 15), dt.time(19, 15)),
    dt.date(2021, 11, 4): (dt.time(18, 15), dt.time(19, 15)),
    dt.date(2022, 10, 24): (dt.time(18, 15), dt.time(19, 15)),
    dt.date(2023, 11, 12): (dt.time(18, 15), dt.time(19, 15)),
    dt.date(2024, 11, 1): (dt.time(18), dt.time(19)),
    dt.date(2025, 10, 21): (dt.time(13, 45), dt.time(14, 45)),
    dt.date(2026, 11, 8): (dt.time(14, 20), dt.time(15, 40)),
}
ANALYTIC_INDICATOR_LENGTHS = {"realized_volatility": 20, "ivp": 252, "pcr": 1}
VOLUME_INDICATOR_LENGTHS = {
    "obv": 1,
    "adl": 1,
    "pvt": 1,
    "mfi": 14,
    "cmf": 20,
    "vwma": 20,
    "force_index": 13,
    "rvol": 20,
}
MATH_COLUMNS = ("open", "high", "low", "close", "volume", "oi", "delta", "theta", "vega", "gamma", "iv")
CONTINUOUS_SUFFIXES = ("-I", "-II", "-III")


def as_date(value):
    return value.date() if isinstance(value, dt.datetime) else value


def session_start(day, kind="index"):
    if kind == "mcx":
        return MCX_OPEN
    if kind == "delta":
        return dt.time(0, 0)
    return MUHURAT_SESSIONS.get(as_date(day), (NSE_OPEN, None))[0]


STOCK_ALIASES = {
    "ZOMATO": "ETERNAL",
    "NIITTECH": "COFORGE",
    "ICICIPRULI": "ICICILIFE",
    "IDFCBANK": "IDFCFIRSTB",
    "INFRATEL": "INDUSTOWER",
    "LTI": "LTM",
    "LTIM": "LTM",
    "SRTRANSFIN": "SHRIRAMFIN",
    "MCDOWELL-N": "UNITDSPR",
    "CADILAHC": "ZYDUSLIFE",
}


def alias_symbol(symbol, root):
    if not isinstance(symbol, str) or not symbol:
        return symbol
    text = symbol.strip().upper()
    for alias, name in STOCK_ALIASES.items():
        if name == root and text.startswith(alias) and not text.startswith(root):
            rest = text[len(alias) :]
            if not rest or rest[:1].isdigit() or rest.startswith(("-I", "_")):
                return root + rest
    return symbol


class DefaultText(str):
    pass


DEFAULT_SEGMENT = DefaultText("OPT")


class assignable:
    def __init__(self, fget):
        self.fget = fget

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        return self.fget(instance)


def stamps_through(stamps, current):
    end = bisect.bisect_left(stamps, current)
    if end < len(stamps) and stamps[end] == current:
        end += 1
    return stamps[:end]


ASOF_NONE = frozenset({"", "none", "null"})


def _clock_formats(text):
    for parse in (
        dt.time.fromisoformat,
        lambda value: dt.datetime.strptime(value, "%H:%M:%S").time(),
        lambda value: dt.datetime.strptime(value, "%H:%M").time(),
    ):
        try:
            return parse(text)
        except ValueError:
            continue
    return None


def asof_moment(asof, day):
    if asof is None:
        return None
    if isinstance(asof, str):
        text = asof.strip()
        if text.lower() in ASOF_NONE:
            return None
        clock = _clock_formats(text)
        if clock is None:
            raise ValueError(f"as_of_time must be 'HH:MM:SS' or 'HH:MM', got {asof!r}")
        return dt.datetime.combine(day, clock)
    if isinstance(asof, dt.datetime):
        return asof
    if isinstance(asof, dt.time):
        return dt.datetime.combine(day, asof)
    raise TypeError(f"as_of_time must be a time string, time or datetime, got {type(asof).__name__}")


def resolve_asof(asof, day, current):
    moment = asof_moment(asof, day)
    if moment is None:
        return None
    label = moment - dt.timedelta(minutes=1)
    return label if current is None or label <= current else None


def is_option_symbol(symbol):
    if not symbol or len(symbol) < 3:
        return False
    symbol = str(symbol).upper()
    if symbol[-2:] in ("CE", "PE"):
        return symbol[-3].isdigit()
    return False


def validate_length(length):
    if isinstance(length, (bool, np.bool_)) or not isinstance(length, (int, np.integer)) or length < 1:
        raise ValueError("length must be a positive integer")
    return int(length)


def resolve_quantity_alias(qty, quantity):
    if quantity is None:
        return qty
    if qty is not None and qty != quantity:
        raise ValueError("qty and quantity must match when both are supplied")
    return quantity if qty is None else qty


def positive_number(value):
    try:
        return (
            not isinstance(value, bool)
            and isinstance(value, (Real, Decimal))
            and math.isfinite(float(value))
            and value > 0
        )
    except (OverflowError, TypeError, ValueError):
        return False


def normalize_zero_lots(qty, lots):
    if isinstance(lots, bool):
        raise ValueError("lots must be a number, not a boolean")
    if lots != 0:
        return qty, lots
    if qty is None:
        raise ValueError("lots=0 requires an explicit qty or quantity")
    if not positive_number(qty):
        raise ValueError("lots=0 requires a finite positive qty or quantity")
    return qty, None


def whole(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    rounded = round(number)
    return int(rounded) if abs(number - rounded) < 1e-9 else None


def field(record, name, default=None):
    if record is None:
        return default
    if isinstance(record, dict):
        return record.get(name, default)
    return getattr(record, name, default)


def plain_number(value):
    if value is None:
        return None
    if isinstance(value, (Decimal, np.floating, np.integer)):
        value = float(value)
    if isinstance(value, float) and value.is_integer():
        return int(value) if abs(value) < 1e15 else value
    return value


def iso_date(value):
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def parse_date(value):
    if value is None or isinstance(value, dt.datetime):
        return value.date() if isinstance(value, dt.datetime) else None
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def epoch_ms(naive_ist):
    if naive_ist is None:
        return None
    if isinstance(naive_ist, dt.datetime):
        moment = naive_ist if naive_ist.tzinfo else naive_ist.replace(tzinfo=IST)
        return int(round(moment.timestamp() * 1000))
    return None


def ist_naive(value):
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value
        return value.astimezone(IST).replace(tzinfo=None)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(IST).replace(tzinfo=None)


def callable_name(value):
    name = getattr(value, "__name__", None) or type(value).__name__
    return str(name)


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float, Decimal, np.integer, np.floating)):
        number = plain_number(value)
        if isinstance(number, float) and not math.isfinite(number):
            return None
        return number
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if callable(value):
        return callable_name(value)
    return str(value)


@lru_cache(maxsize=8192)
def contract_expiry(symbol):
    if not symbol:
        return None
    match = re.fullmatch(r".+?(\d{2}[A-Z]{3}\d{2})(?:\d+(?:\.\d+)?(?:CE|PE)|FUT)", symbol)
    if match is None:
        return None
    try:
        return dt.datetime.strptime(match[1], "%d%b%y").date()
    except ValueError:
        return None


def expiry_dte(data, expiry, stamp):
    if expiry is None or stamp is None:
        return None
    day = as_date(stamp)
    expiry = as_date(expiry)
    sessions = getattr(data, "allTradingDays", None)
    if not sessions:
        return None
    ordered = sorted({as_date(item) for item in sessions})
    indices = {date: index for index, date in enumerate(ordered)}
    last = ordered[-1]
    if day not in indices:
        return None
    if expiry in indices:
        return indices[expiry] - indices[day]
    if expiry > last and np.is_busday(expiry):
        offset = dt.timedelta(days=1)
        return indices[last] - indices[day] + int(np.busday_count(last + offset, expiry + offset))
    return None


def contract_dte(data, symbol, stamp):
    try:
        return expiry_dte(data, contract_expiry(symbol), stamp)
    except Exception:
        return None


def calendar_dte(expiry, stamp):
    if not expiry or stamp is None:
        return None
    return (as_date(expiry) - as_date(stamp)).days


def nearest_dte(data, stamp, expiry_type):
    if stamp is None:
        return None
    day = as_date(stamp)
    current_day = getattr(data, "_currentDay", None)
    if current_day is None:
        current_stamp = getattr(data, "_currentCandle", None)
        current_day = current_stamp.date() if isinstance(current_stamp, dt.datetime) else None
    if day == current_day:
        try:
            return data.calculateDTE(expiry_type, 0)
        except Exception:
            return None
    return None


def to_python_datetime(value):
    if isinstance(value, dt.datetime):
        return value
    if not isinstance(value, np.datetime64):
        raise TypeError("to_datetime expects a numpy.datetime64 or datetime.datetime scalar")
    converted = value.astype("datetime64[us]").item()
    if not isinstance(converted, dt.datetime):
        raise ValueError("to_datetime requires a valid timestamp within Python's datetime range")
    return converted


SAME_SIDE_COLUMNS = ("open", "high", "low", "close", "volume", "oi")
CROSS_SIDE_COLUMNS = ("open", "high", "low", "close", "volume", "delta", "theta", "vega", "gamma", "iv")


def _column_names(frame):
    names = getattr(frame, "columns", None)
    return tuple(frame.keys() if names is None else names)


def _column(frame, name):
    values = frame[name]
    return np.asarray(values.to_numpy() if hasattr(values, "to_numpy") else values)


def _last_seen_rows(stamps, source):
    stamps = np.asarray(stamps)
    source = np.asarray(source)
    if not stamps.size:
        return np.empty(0, dtype=np.int64)
    if not source.size:
        return None
    slots = np.searchsorted(source, stamps)
    found = slots < source.size
    found &= source[np.minimum(slots, source.size - 1)] == stamps
    if not found.any():
        return None
    rows = np.maximum.accumulate(np.where(found, slots, -1))
    rows[rows < 0] = slots[found.argmax()]
    return rows


def _aligned(frame, stamps, names):
    rows = _last_seen_rows(stamps, _column(frame, "datetime"))
    if rows is None:
        return {name: np.full(len(stamps), np.nan, dtype=np.float64) for name in names}
    return {name: _column(frame, name).astype(np.float64, copy=False)[rows] for name in names}


def combine_premium_frames(legs):
    if not legs:
        return {}
    base, side, _ = legs[0]
    out = {}
    for name in _column_names(base):
        values = _column(base, name)
        out[name] = values.astype(np.float64, copy=False) if name in MATH_COLUMNS else values
    for frame, option_type, operator in legs[1:]:
        sign = 1.0 if operator == "ADD" else -1.0
        names = SAME_SIDE_COLUMNS if option_type == side else CROSS_SIDE_COLUMNS
        other = _aligned(frame, out["datetime"], names)
        moved = {name: sign * other[name] for name in names}
        if option_type != side:
            upper = out["high"] + moved.pop("low")
            lower = out["low"] + moved.pop("high")
            out["open"] = out["open"] + moved.pop("open")
            out["high"] = np.maximum(upper, lower)
            out["low"] = np.minimum(upper, lower)
        for name, change in moved.items():
            out[name] = out[name] + change
        side = option_type
    return out
