import datetime as dt
import re
from collections.abc import Mapping
from functools import lru_cache

import numpy as np

VOLUME_INDICATOR_LENGTHS = dict(obv=1, adl=1, pvt=1, mfi=14, cmf=20, vwma=20, force_index=13, rvol=20)
ANALYTIC_INDICATOR_LENGTHS = dict(realized_volatility=20, ivp=252, pcr=1)
OPTION_SYMBOL = re.compile(r"(.+?)(\d\d[A-Z]{3}\d\d)(\d+(?:\.\d+)?)([CP]E)")
PCR_FIELDS = ("oi", "volume")


def _is_number(value):
    if isinstance(value, (bool, np.bool_)):
        return False
    return isinstance(value, (int, float, np.integer, np.floating)) and bool(np.isfinite(value))


def validate_length(length):
    if isinstance(length, (int, np.integer)) and not isinstance(length, (bool, np.bool_)) and length >= 1:
        return int(length)
    raise ValueError("length must be a positive integer")


def _vector(values, name):
    try:
        array = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain numeric values") from exc
    if array.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    return array


def _columns(df, *names):
    frame = df() if callable(df) else df
    arrays = []
    for name in names:
        if frame is None or name not in frame:
            raise ValueError(f"Missing required column: {name}")
        array = _vector(frame[name], name)
        if arrays and len(array) != len(arrays[0]):
            raise ValueError("Indicator columns must have equal lengths")
        if not np.isfinite(array).all():
            raise ValueError(f"{name} must contain finite values")
        if name == "volume" and (array < 0).any():
            raise ValueError("volume must be non-negative")
        arrays.append(array)
    return arrays


def _observations(values, name):
    if callable(values):
        values = values()
    if values is None:
        raise ValueError(f"{name} data is required")
    array = _vector(values, name)
    if np.isinf(array).any():
        raise ValueError(f"{name} must not contain infinity")
    return array


def _window(values, length):
    import pandas as pd

    return pd.Series(values, copy=False).rolling(length, min_periods=length)


def _rolling_sum(values, length):
    return _window(values, length).sum().to_numpy()


def _ratio(numerator, denominator, fill=np.nan):
    out = np.full(len(numerator), fill)
    np.divide(numerator, denominator, out=out, where=denominator != 0)
    return out


def _after_first(first, rest, size):
    out = np.full(size, first)
    out[1:] = rest
    return out


def _per_volume(values, volume, length):
    return _ratio(_rolling_sum(values, length), _rolling_sum(volume, length))


def _flow_volume(high, low, close, volume):
    if (high < low).any():
        raise ValueError("high must be greater than or equal to low")
    position = (close - low) - (high - close)
    return _ratio(position, high - low, 0.0) * volume


def obv(df):
    close, volume = _columns(df, "close", "volume")
    return np.cumsum(_after_first(0.0, np.sign(np.diff(close)) * volume[1:], len(close)))


def adl(df):
    return np.cumsum(_flow_volume(*_columns(df, "high", "low", "close", "volume")))


def pvt(df):
    close, volume = _columns(df, "close", "volume")
    previous = close[:-1]
    growth = _ratio(np.diff(close), previous, 0.0)
    return np.cumsum(_after_first(0.0, growth, len(close)) * volume)


def mfi(df, length=14):
    length = validate_length(length)
    high, low, close, volume = _columns(df, "high", "low", "close", "volume")
    typical_price = (high + low + close) / 3.0
    if (typical_price < 0).any():
        raise ValueError("MFI requires non-negative typical prices")
    money_flow = typical_price * volume
    move = np.diff(typical_price, prepend=typical_price[:1])
    inflow, outflow = (_rolling_sum(np.where(side, money_flow, 0.0), length) for side in (move > 0, move < 0))
    index = 100.0 * _ratio(inflow, inflow + outflow)
    index[:length] = np.nan
    return index


def cmf(df, length=20):
    length = validate_length(length)
    high, low, close, volume = _columns(df, "high", "low", "close", "volume")
    return _per_volume(_flow_volume(high, low, close, volume), volume, length)


def vwma(df, length=20):
    length = validate_length(length)
    close, volume = _columns(df, "close", "volume")
    return _per_volume(close * volume, volume, length)


def force_index(df, length=13):
    import pandas as pd

    length = validate_length(length)
    close, volume = _columns(df, "close", "volume")
    force = _after_first(np.nan, np.diff(close) * volume[1:], len(close))
    smoothed = pd.Series(force, copy=False).ewm(span=length, adjust=False, min_periods=length)
    return smoothed.mean().to_numpy()


def rvol(df, length=20):
    length = validate_length(length)
    (volume,) = _columns(df, "volume")
    average = _rolling_sum(volume[:-1], length) / length
    return _ratio(volume, _after_first(np.nan, average, len(volume)))


def realized_volatility(close, length=20, annualization=252):
    length = validate_length(length)
    if length < 2:
        raise ValueError("realized_volatility length must be at least 2")
    if not _is_number(annualization) or annualization <= 0:
        raise ValueError("annualization must be a finite positive number")
    prices = _observations(close, "close")
    if (prices <= 0).any():
        raise ValueError("realized_volatility requires positive close prices")
    log_returns = _after_first(np.nan, np.diff(np.log(prices)), len(prices))
    deviation = _window(log_returns, length).std(ddof=1).to_numpy()
    return deviation * np.sqrt(float(annualization)) * 100.0


def ivp(iv, length=252):
    length = validate_length(length)
    values = _observations(iv, "iv")
    if (values < 0).any():
        raise ValueError("iv must be non-negative")
    observed = np.where(values == 0, np.nan, values)
    ranks = _window(observed, length + 1).rank(method="min").to_numpy()
    return (ranks - 1.0) * (100.0 / length)


@lru_cache(maxsize=8192)
def _parse_option(symbol):
    parts = OPTION_SYMBOL.fullmatch(symbol)
    if not parts:
        return None
    root, expiry, strike, side = parts.groups()
    return root, dt.datetime.strptime(expiry, "%d%b%y").date(), float(strike), side


def _pcr_expiry(expiry):
    if expiry is None:
        return None
    import pandas as pd

    if not isinstance(expiry, (str, dt.date, np.datetime64, pd.Timestamp)):
        raise ValueError("expiry must be a date, ISO date string, or None")
    stamp = pd.Timestamp(expiry)
    if pd.isna(stamp):
        raise ValueError("expiry must be a valid date")
    return stamp.date()


def _pcr_selector(underlying, expiry, strike_min, strike_max):
    if any(bound is not None and (not _is_number(bound) or bound < 0) for bound in (strike_min, strike_max)):
        raise ValueError("PCR strike bounds must be finite non-negative numbers")
    if None not in (strike_min, strike_max) and strike_min > strike_max:
        raise ValueError("strike_min must not exceed strike_max")

    def selected(contract):
        root, contract_expiry, strike, _ = contract
        if root != underlying or expiry not in (None, contract_expiry):
            return False
        return not (strike_min is not None and strike < strike_min) and not (
            strike_max is not None and strike > strike_max
        )

    return selected


def _snapshot_value(payload, field):
    if not isinstance(payload, Mapping):
        raise ValueError("Option snapshot payloads must be mappings")
    raw = payload.get(field)
    try:
        value = float(np.nan if raw is None else raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"PCR {field} must be numeric") from exc
    if value < 0 or np.isinf(value):
        raise ValueError(f"PCR {field} must be non-negative and finite")
    return value


def pcr(chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
    if not isinstance(underlying, str) or not underlying.strip():
        raise ValueError("underlying must be a non-empty symbol")
    if field not in PCR_FIELDS:
        raise ValueError("PCR field must be 'oi' or 'volume'")
    selected = _pcr_selector(underlying.strip().upper(), _pcr_expiry(expiry), strike_min, strike_max)
    snapshot = chain() if callable(chain) else chain
    if not isinstance(snapshot, Mapping):
        raise ValueError("chain must be a symbol-to-payload mapping from getMultiData()")
    sides = {"CE": [0, 0.0], "PE": [0, 0.0]}
    missing = 0
    for symbol, payload in snapshot.items():
        contract = _parse_option(str(symbol))
        if contract is None or not selected(contract):
            continue
        tally = sides[contract[3]]
        tally[0] += 1
        value = _snapshot_value(payload, field)
        missing += bool(np.isnan(value))
        tally[1] += value
    (calls, call_total), (puts, put_total) = sides["CE"], sides["PE"]
    usable = calls and puts and not missing and call_total > 0
    return {
        "PCR": put_total / call_total if usable else np.nan,
        "put_total": put_total,
        "call_total": call_total,
        "put_contracts": puts,
        "call_contracts": calls,
        "missing_contracts": missing,
    }
