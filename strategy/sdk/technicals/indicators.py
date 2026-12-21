import datetime
import sys
import warnings

import numpy as np

from strategy.sdk.base.support import session_start
from strategy.sdk.technicals import indicators_price as price
from strategy.sdk.technicals import indicators_volume as volume_indicators
from strategy.sdk.technicals.indicators_kernels import (
    cpr_levels,
    orb_columns,
    pivot_columns_with_daily_close,
    previous_session_columns,
    session_index_columns,
)
from strategy.sdk.technicals.indicators_kernels import vwap as session_vwap

warnings.filterwarnings("ignore")

MCX_MUHURAT_OPENS = {
    datetime.date(2018, 11, 7): datetime.time(17, 30),
    datetime.date(2019, 10, 27): datetime.time(18, 15),
    datetime.date(2020, 11, 14): datetime.time(18, 15),
    datetime.date(2021, 11, 4): datetime.time(18, 15),
    datetime.date(2022, 10, 24): datetime.time(18, 15),
    datetime.date(2023, 11, 12): datetime.time(18, 15),
    datetime.date(2024, 11, 1): datetime.time(18, 0),
    datetime.date(2025, 10, 21): datetime.time(13, 45),
    datetime.date(2026, 11, 8): datetime.time(14, 20),
}


def _session_open(day, kind):
    if kind == "mcx":
        return MCX_MUHURAT_OPENS.get(day, datetime.time(9, 0))
    return session_start(day, kind)


def _value(data):
    return data() if callable(data) else data


def _series(data):
    data = _value(data)
    return data.to_numpy() if _is_polars(data, "Series") else data


def _is_pandas(data, *names):
    pd = sys.modules.get("pandas")
    return pd is not None and isinstance(data, tuple(getattr(pd, name) for name in names))


def _is_polars(data, *names):
    pl = sys.modules.get("polars")
    return pl is not None and isinstance(data, tuple(getattr(pl, name) for name in names))


def _time(text):
    parts = text.split(":")
    return datetime.time(int(parts[0]), int(parts[1]), int(parts[2]))


def _sorted_columns(df, names, label):
    import pandas as pd

    datetimes = pd.to_datetime(np.asarray(df["datetime"]))
    valid = ~pd.isna(datetimes)
    if not np.any(valid):
        raise Exception(f"No valid datetime values found for {label} Indicator.")
    datetimes = datetimes[valid]
    order = np.argsort(datetimes)
    columns = {name: np.asarray(df[name])[valid][order] for name in names}
    return datetimes[order], columns


def _previous_range(df, currentDay, prevDays, names, label, missing):
    import pandas as pd

    datetimes, columns = _sorted_columns(df, names, label)
    current_day = pd.Timestamp(currentDay).date()
    earlier = [day for day in sorted(set(datetimes.date)) if day < current_day]
    if not earlier:
        raise Exception(missing)
    try:
        first = earlier[-prevDays]
    except IndexError:
        first = earlier[0]
    start = np.datetime64(datetime.datetime.combine(first, datetime.time(0, 0, 0)))
    end = np.datetime64(datetime.datetime.combine(current_day, datetime.time(0, 0, 0)))
    stamps = datetimes.to_numpy()
    mask = (stamps >= start) & (stamps <= end)
    if not np.any(mask):
        raise Exception(f"No data found for {label} Indicator.")
    return {name: values[mask] for name, values in columns.items()}


def _pivots(high, low, close):
    pp = (high + low + close) / 3
    return {
        "PP": pp,
        "R1": 2 * pp - low,
        "S1": 2 * pp - high,
        "R2": pp + (high - low),
        "S2": pp - (high - low),
        "R3": high + 2 * (pp - low),
        "S3": low - 2 * (high - pp),
    }


class Indicators:
    _session_kind = "index"

    def __init__(self):
        self.indicatorsName = {
            "sma": self.sma,
            "ema": self.ema,
            "supertrend": self.supertrend,
            "heikenashi": self.heikenashi,
            "vwap": self.vwap,
            "obv": self.obv,
            "adl": self.adl,
            "pvt": self.pvt,
            "mfi": self.mfi,
            "cmf": self.cmf,
            "vwma": self.vwma,
            "force_index": self.force_index,
            "rvol": self.rvol,
            "realized_volatility": self.realized_volatility,
            "ivp": self.ivp,
            "pcr": self.pcr,
            "rsi": self.rsi,
            "bbands": self.bbands,
            "hl2": self.hl2,
            "hlc3": self.hlc3,
            "stoch_oscillator": self.stoch_oscillator,
            "stoch_rsi": self.stoch_rsi,
            "adx": self.adx,
            "macd": self.macd,
            "prevDaysRange": self.prevRangeHL,
            "pivotpoints": self.pivotpoints,
            "orb": self.ORB,
            "cci": self.CCI,
            "parabolicSAR": self.parabolicSAR,
            "donchian_channels": self.donchian_channels,
            "williams_R": self.williamsR,
            "fisher_transform": self.fisher_transform,
            "fractals": self.fractals,
            "atr": self.atr,
            "cpr": self.CPR,
            "keltner": self.keltner,
            "session_index": self.session_index,
        }

    def heikenashi(self, df):
        df = _value(df)
        n = len(df["close"])
        if not n:
            empty = np.empty(0, dtype=np.float64)
            return {
                "datetime": df["datetime"],
                "open": empty,
                "high": empty.copy(),
                "low": empty.copy(),
                "close": empty.copy(),
            }
        ha_close = (df["open"] + df["high"] + df["low"] + df["close"]) / 4.0
        ha_open = np.empty(n, dtype=np.float64)
        ha_open[0] = (df["open"][0] + df["close"][0]) / 2.0
        for i in range(1, n):
            ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2.0
        ha_high = np.maximum.reduce([df["high"], ha_open, ha_close])
        ha_low = np.minimum.reduce([df["low"], ha_open, ha_close])
        return {
            "datetime": df["datetime"],
            "open": ha_open,
            "high": ha_high,
            "low": ha_low,
            "close": ha_close,
        }

    def reqPandas(self, data):
        import pandas as pd

        try:
            polars = _is_polars(data, "DataFrame", "Series")
            if not isinstance(data, (pd.DataFrame, pd.Series)) and not polars and hasattr(data, "keys"):
                return pd.DataFrame({key: np.asarray(data[key]) for key in data.keys()})
            if polars:
                return data.to_pandas()
            if isinstance(data, np.ndarray):
                return pd.Series(data)
            return data
        except Exception:
            return data

    def reqPolars(self, data):
        try:
            if _is_pandas(data, "DataFrame", "Series"):
                import polars as pl

                pd = sys.modules["pandas"]
                if isinstance(data.index, pd.DatetimeIndex):
                    data = data.reset_index()
                return pl.from_pandas(data)
            return data
        except Exception:
            return data

    def fractals(self, df, period=2):
        df = _value(df)
        up, down = price.fractals(_series(df["high"]), _series(df["low"]), periods=period)
        return {"up": df["high"][up], "down": df["low"][down]}

    def atr(self, df, length=14):
        df = _value(df)
        return price.atr(
            high=_series(df["high"]), low=_series(df["low"]), close=_series(df["close"]), period=length
        )

    def sma(self, close, length, offset=None):
        return price.sma(data=_series(close), period=length)

    def ema(self, close=None, length=None, offset=None, name=None):
        return price.ema(data=_series(close), period=length)

    def keltner(self, high, low, close, length=20, multiplier=2.0, atr_length=None):
        upper, middle, lower = price.keltner(
            high=_series(high),
            low=_series(low),
            close=_series(close),
            ema_period=length,
            atr_period=length if atr_length is None else atr_length,
            multiplier=multiplier,
        )
        return {"KC upper": upper, "KC middle": middle, "KC lower": lower}

    def session_index(self, df, session_open=None):
        df = _value(df)
        kind = self._session_kind
        if session_open is None:
            return session_index_columns(df["datetime"], lambda day: _session_open(day, kind))
        return session_index_columns(df["datetime"], lambda day: session_open)

    def supertrend(self, high, low, close, length, multiplier, like="TV | chartsIQ"):
        trend, _ = price.supertrend(
            high=_series(high), low=_series(low), close=_series(close), period=length, multiplier=multiplier
        )
        return trend

    def vwap(self, df, source="hlc3", session="daily"):
        df = _value(df)
        values, _ = session_vwap(
            high=df["high"],
            low=df["low"],
            close=df["close"],
            volume=df["volume"],
            datetime_arr=df["datetime"],
            source=source,
            session=session,
        )
        return values

    def obv(self, df):
        return volume_indicators.obv(df)

    def adl(self, df):
        return volume_indicators.adl(df)

    def pvt(self, df):
        return volume_indicators.pvt(df)

    def mfi(self, df, length=14):
        return volume_indicators.mfi(df, length=length)

    def cmf(self, df, length=20):
        return volume_indicators.cmf(df, length=length)

    def vwma(self, df, length=20):
        return volume_indicators.vwma(df, length=length)

    def force_index(self, df, length=13):
        return volume_indicators.force_index(df, length=length)

    def rvol(self, df, length=20):
        return volume_indicators.rvol(df, length=length)

    def realized_volatility(self, close, length=20, annualization=252):
        return volume_indicators.realized_volatility(close, length, annualization)

    def ivp(self, iv, length=252):
        return volume_indicators.ivp(iv, length)

    def pcr(self, chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
        return volume_indicators.pcr(chain, underlying, expiry, field, strike_min, strike_max)

    def rsi(self, close, length, offset=None):
        return price.rsi(data=_series(close), period=length)

    def bbands(self, close, length, stdDev=2, mode="sma", offset=None):
        close = _series(close)
        upper, middle, lower = price.bbands(data=close, period=length, std_dev=stdDev)
        width, percent = price.bollinger_width_percent(close, length, stdDev)
        return {
            "BB lower": lower,
            "BB middle": middle,
            "BB upper": upper,
            "BB bandwidth": width,
            "BB percent": percent,
        }

    def stoch_oscillator(self, high, low, close, k, d, smooth_k, mode=None, offset=None):
        pr_k, pr_d = price.stochastic(
            high=_series(high),
            low=_series(low),
            close=_series(close),
            k_period=k,
            smooth_k=smooth_k,
            d_period=d,
        )
        return {"%K": pr_k, "%D": pr_d}

    def stoch_rsi(self, close, length, rsi_length, k, d, mode=None, offset=None):
        pr_k, pr_d = price.stochrsi(
            data=_series(close), rsi_period=rsi_length, stoch_period=length, k_period=k, d_period=d
        )
        return {"%K": pr_k, "%D": pr_d}

    def adx(self, high, low, close, length, length_signal, offset=None):
        di_plus, di_minus, adx = price.adx(
            high=_series(high), low=_series(low), close=_series(close), period=length
        )
        return {"ADX": adx, "DI +": di_plus, "DI -": di_minus}

    def macd(self, close, fast, slow, signal, offset=None):
        line, signal_line, hist = price.macd(
            _series(close), fast_period=fast, slow_period=slow, signal_period=signal
        )
        return {"MACD": line, "Histogram": hist, "Signal": signal_line}

    def hl2(self, df, offset=None):
        df = _value(df)
        return (df["high"] + df["low"]) / 2.0

    def hlc3(self, df, offset=None):
        df = _value(df)
        return (df["high"] + df["low"] + df["close"]) / 3.0

    def prevRangeHL(self, df, currentDay, prevDays=1):
        df = _value(df)
        columns = previous_session_columns(df, currentDay, prevDays)
        if columns is None:
            columns = _previous_range(
                df,
                currentDay,
                prevDays,
                ("open", "high", "low", "close"),
                "prevRangeHL_np",
                "prevDays not found for prevRange Indicator.",
            )
        return {
            "range Open": columns["open"][0],
            "range High": np.max(columns["high"]),
            "range Low": np.min(columns["low"]),
            "range Close": columns["close"][-1],
        }

    def pivotpoints(self, df, currentDay, daily_df=None):
        df = _value(df)
        if daily_df is not None:
            levels = cpr_levels(pivot_columns_with_daily_close(df, currentDay, daily_df))
            return {key: levels[key] for key in ("PP", "R1", "S1", "R2", "S2", "R3", "S3")}
        columns = previous_session_columns(df, currentDay)
        if columns is None:
            columns = _previous_range(
                df,
                currentDay,
                1,
                ("high", "low", "close"),
                "pivotpoints_np",
                "prevDays not found for pivotpoints Indicator.",
            )
        return _pivots(np.max(columns["high"]), np.min(columns["low"]), columns["close"][-1])

    def ORB(self, currentDay, df, length={"type": "custom", "length": "", "startpt": "", "endpt": ""}):  # noqa: B006
        df = _value(df)
        columns = orb_columns(df, currentDay, length)
        if columns is None:
            import pandas as pd

            datetimes = pd.to_datetime(np.asarray(df["datetime"]))
            current_day = pd.Timestamp(currentDay).date()
            day_mask = datetimes.date == current_day
            if not np.any(day_mask):
                raise Exception("currentDay not found for ORB_np Indicator.")
            if length["type"] == "candle":
                count = int(length["length"])
                if count <= 0:
                    raise Exception("length must be greater than 0 for candle ORB.")
                columns = {
                    key: np.asarray(df[key])[day_mask][:count] for key in ("open", "high", "low", "close")
                }
            elif length["type"] == "custom":
                start = np.datetime64(datetime.datetime.combine(current_day, _time(length["startpt"])))
                end = np.datetime64(datetime.datetime.combine(current_day, _time(length["endpt"])))
                stamps = datetimes.to_numpy()
                mask = day_mask & (stamps >= start) & (stamps <= end)
                columns = {key: np.asarray(df[key])[mask] for key in ("open", "high", "low", "close")}
            else:
                raise Exception("Invalid ORB length type.")
            if len(columns["open"]) == 0:
                raise Exception("No data found for selected ORB range.")
        return {
            "range High": np.max(columns["high"]),
            "range Low": np.min(columns["low"]),
            "range Close": columns["close"][-1],
            "range Open": columns["open"][0],
        }

    def CCI(self, df, length=20, constant=0.015):
        df = _value(df)
        return price.cci(_series(df["high"]), _series(df["low"]), _series(df["close"]), period=length)

    def parabolicSAR(self, high, low, start=0.02, increment=0.02, maximum=0.2, offset=None):
        return price.psar(_series(high), _series(low), acceleration=start, maximum=maximum)

    def donchian_channels(self, high, low, length=20, offset=None):
        upper, basis, lower = price.donchian(_series(high), _series(low), period=length)
        return {"Upper": upper, "Basis": basis, "Lower": lower}

    def williamsR(self, high, low, close, length=14, offset=None):
        return price.williams_r(_series(high), _series(low), _series(close), period=length)

    def fisher_transform(self, high, low, length=9, offset=None):
        fisher, trigger = price.fisher(_series(high), _series(low), length=length)
        return {"Fisher": fisher, "Trigger": trigger}

    def CPR(self, df, currentDay, daily_df=None):
        df = _value(df)
        if daily_df is not None:
            return cpr_levels(pivot_columns_with_daily_close(df, currentDay, daily_df))
        if "datetime" in df and not (_is_pandas(df, "DataFrame") and _is_pandas(df.index, "DatetimeIndex")):
            columns = previous_session_columns(df, currentDay)
            if columns is not None:
                return cpr_levels(columns)
        import pandas as pd

        df = self.reqPandas(df)
        if isinstance(df.index, pd.DatetimeIndex):
            days = list(set(df.index.date))
        else:
            days = list(df["datetime"].dt.date.unique())
            df = df.set_index("datetime")
        days.sort()
        earlier = [day for day in days if day < currentDay]
        if not earlier:
            raise Exception("prevDays not found for pivotpoints Indicator.")
        if not isinstance(df.index, pd.DatetimeIndex):
            df.index = pd.to_datetime(df.index, errors="coerce")
        df = df[~df.index.isna()]
        df = df[~df.index.duplicated(keep="last")].sort_index(kind="mergesort")
        rng = df[f"{earlier[-1]} 00:00:00" : f"{currentDay} 00:00:00"]
        return cpr_levels(
            {"high": rng["high"].to_numpy(), "low": rng["low"].to_numpy(), "close": rng["close"].to_numpy()}
        )
