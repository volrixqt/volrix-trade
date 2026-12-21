from __future__ import annotations

import datetime
import sys

import numpy as np

from strategy.sdk.base.strategy_common import current_context, indicator_requirements
from strategy.sdk.base.support import combine_premium_frames, session_start, to_python_datetime
from strategy.sdk.market.npdata import later_than
from strategy.sdk.market.option_metrics import SymbolOptionMetrics

_UNFED = (
    "No candles today for {symbol} ({key}) up to the {now:%H:%M} candle, {minutes} minutes after the "
    "{opened:%H:%M} open: the data stream isn't carrying it (an account of its selection may not be logged "
    "in; see Settings → Market data) or it hasn't traded or quoted since the open. {ending}"
)
_UNFED_END = "Its series ends at {end:%d %b %H:%M}, so its latest bar is from an earlier day."
_UNFED_EMPTY = "It has no earlier candles either."


def _is_polars_frame(data):
    pl = sys.modules.get("polars")
    return pl is not None and isinstance(data, pl.DataFrame)


def _pandas_frame(frame):
    import pandas as pd

    columns = {}
    for name in frame.columns:
        values = frame[name].to_numpy()
        if values.dtype.kind == "M" and np.datetime_data(values.dtype)[0] == "D":
            values = values.astype("datetime64[ms]")
        columns[name] = values
    return pd.DataFrame(columns)


class StrategyDataMixin:
    def _report_unfed(self):
        take = getattr(self._data, "take_unfed", None)
        if not callable(take):
            return
        for symbol, key, opened, now, end in take():
            text = _UNFED.format(
                symbol=symbol,
                key=key,
                now=now,
                opened=opened,
                minutes=int((now - opened).total_seconds() // 60),
                ending=_UNFED_END.format(end=end) if end is not None else _UNFED_EMPTY,
            )
            self._log(text, "warning", update=f"data:{key}")

    def getCandleData(self, symbol, startTime=None, endTime=None, timeframe=None, candleCount=None):
        if endTime is not None:
            now = getattr(self._data, "_currentCandle", None)
            if now is not None and later_than(endTime, now):
                endTime = now
        data = self._data.getCandleData(
            symbol=self._aliased(symbol),
            startTime=startTime,
            endTime=endTime,
            timeframe=timeframe,
            candleCount=candleCount,
        )
        self._report_unfed()
        up_to_now = getattr(type(data), "_up_to_now", None)
        if up_to_now is not None:
            data = up_to_now(data)
        return data

    def register_option_metrics(
        self,
        name,
        expiry_type="monthly",
        expiry_number=0,
        ivp_length=252,
        sampling="daily",
        strike_min=None,
        strike_max=None,
        iv_history=None,
    ):
        if self._option_metrics is None:
            self._option_metrics = SymbolOptionMetrics(self._data)
        manager = self._option_metrics
        manager.register(
            name,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            ivp_length=ivp_length,
            sampling=sampling,
            strike_min=strike_min,
            strike_max=strike_max,
            iv_history=iv_history,
        )
        handler = self._data
        self.attrNames[name] = lambda: manager.read(name, handler._currentCandle)

    def getMultiData(self, symbols=None, position=None, ts=None):
        if isinstance(symbols, (list, tuple)):
            symbols = [self._aliased(symbol) for symbol in symbols]
        return self._data.getMultiData(
            ts=ts, position=position, symbols=symbols if symbols is not None else []
        )

    def getTimestampData(self, symbol=None, position=None, ts=None, timeframe=None):
        return self._data.getTimestampData(
            symbol=self._aliased(symbol), position=position, ts=ts, timeframe=timeframe
        )

    def getCurrentData(self, symbol=None, position=None):
        return self._data.getCurrentData(self._aliased(symbol), position=position)

    def set_data(self, name):
        self._fixData[name] = {}
        self.CM.reset_key(name)
        self.attrNames[name]()
        self.CM.reset_key(name)

    def reset_data(self, name):
        if name in self._fixData:
            del self._fixData[name]
        self._resolvedAttrs.pop(name, None)

    def getSyntheticFut(
        self,
        exp=None,
        dataLength=None,
        strike=None,
        candleType="candlestick",
        timeFrame=None,
        name=None,
        idx=None,
        asof=None,
    ):
        if name not in self.attrNames:
            params = dict(
                exp=exp,
                dataLength=dataLength,
                strike=strike,
                candleType=candleType,
                timeFrame=timeFrame,
                name=name,
                idx=idx,
                asof=asof,
            )
            self.attrNames[name] = lambda: self.getSyntheticFut(**params)
            return None
        exp = exp or self._default_expiry()
        strike_selection = strike or {"by": "moneyness", "at": 0}
        ce = self.getOptSymbol(strike_selection, exp, "CE", asof=asof)
        if not ce or not isinstance(ce, str):
            return None
        try:
            selected = float(ce[len(self.symbolName) + 7 : -2])
        except ValueError:
            return None
        if self._kind == "stock":
            legs = [
                {"strike": {"by": "strike", "at": selected}, "exp": exp, "opType": "CE"},
                "SUB",
                {"strike": {"by": "strike", "at": selected}, "exp": exp, "opType": "PE"},
            ]
        else:
            legs = [{"symbol": ce, "opType": "CE"}, "SUB", {"symbol": ce[:-2] + "PE", "opType": "PE"}]
        data = self.getCombinedPremium(
            strikes=legs,
            dataLength=dataLength,
            candleType=candleType,
            timeFrame=timeFrame,
            asof=asof,
            forSynth=True,
        )
        if data is None:
            return None
        data = {
            name: values + selected if name in ("open", "high", "low", "close") else values
            for name, values in data.items()
        }
        return self._to_numpy_dict(data)

    def register_synthetic_futures_data(
        self,
        exp=None,
        previous_trading_days=None,
        strike_selection=None,
        candle_type="candlestick",
        timeframe=None,
        name=None,
        idx=None,
        as_of_time=None,
    ):
        return self.getSyntheticFut(
            exp=exp,
            dataLength=previous_trading_days,
            strike=strike_selection,
            candleType=candle_type,
            timeFrame=timeframe,
            name=name,
            idx=idx,
            asof=as_of_time,
        )

    def getCombinedPremium(
        self,
        strikes,
        dataLength=None,
        candleType="candlestick",
        idx=None,
        timeFrame=None,
        asof=None,
        name=None,
        forSynth=False,
    ):
        if name not in self.attrNames and not forSynth:
            params = dict(
                strikes=strikes,
                dataLength=dataLength,
                candleType=candleType,
                idx=idx,
                timeFrame=timeFrame,
                asof=asof,
                name=name,
                forSynth=forSynth,
            )
            self.attrNames[name] = lambda: self.getCombinedPremium(**params)
            return None
        timeFrame = self.timeframe if not timeFrame else timeFrame
        context = current_context.get()
        history_days = self._resolve_history_days(
            dataLength=dataLength, timeFrame=timeFrame, minCandles=20, context=context
        )
        start_time = self._resolve_history_start_time(history_days)
        timeframe = self._data.timeframe if not timeFrame else timeFrame
        if name in self._fixData and self._fixData.get(name) == {}:
            fixed = []
            for item in strikes:
                if isinstance(item, dict):
                    fixed.append(
                        {
                            "symbol": self.getOptSymbol(
                                item["strike"], item["exp"], item["opType"], asof=asof
                            ),
                            "opType": item["opType"],
                        }
                    )
                else:
                    fixed.append(item)
            self._fixData[name] = {
                "strikes": fixed,
                "exp": [
                    self.getExpiry(expType=item["exp"]["expType"], expNo=self._exp_number(item["exp"]))
                    for item in strikes
                    if not isinstance(item, str)
                ],
            }
            return None
        if name in self._fixData:
            if all(expiry >= self.currentDay for expiry in self._fixData[name]["exp"]):
                strikes = self._fixData[name]["strikes"]
            else:
                self.reset_data(name)
        current_candle = self._data._currentCandle
        if self._combinedPremiumCacheCandle != current_candle:
            self._combinedPremiumCache.clear()
            self._combinedPremiumCacheCandle = current_candle
        operator = None
        cache_legs = []
        for item in strikes:
            if isinstance(item, dict):
                symbol = item.get("symbol")
                if symbol is None:
                    symbol = self.getOptSymbol(item["strike"], item["exp"], item["opType"], asof=asof)
                cache_legs.append((symbol, item["opType"], operator))
            if isinstance(item, str):
                operator = item
        cache_key = (name, tuple(cache_legs), timeframe, start_time, candleType, bool(forSynth))
        cached = self._combinedPremiumCache.get(cache_key)
        if cached is not None:
            return cached
        frames = []
        for symbol, option_type, preceding in cache_legs:
            data = self._data.getCandleData(symbol=symbol, timeframe=timeframe, startTime=start_time)
            self._report_unfed()
            if data is None:
                return None
            frames.append((data, option_type, preceding))
        combined = combine_premium_frames(frames)
        if candleType == "heikenashi":
            import polars as pl

            result = self.INDICATORS.indicatorsName["heikenashi"](df=pl.DataFrame(combined))
        elif forSynth:
            result = dict(combined)
        else:
            result = combined
        if forSynth:
            self._combinedPremiumCache[cache_key] = result
            return result
        self._combinedPremiumCache[cache_key] = result
        return result

    def register_combined_premium_data(
        self,
        option_legs,
        previous_trading_days=None,
        candle_type="candlestick",
        idx=None,
        timeframe=None,
        as_of_time=None,
        name=None,
    ):
        return self.getCombinedPremium(
            strikes=option_legs,
            dataLength=previous_trading_days,
            candleType=candle_type,
            idx=idx,
            timeFrame=timeframe,
            asof=as_of_time,
            name=name,
        )

    def to_datetime(self, value):
        return to_python_datetime(value)

    def _to_numpy_dict(self, data):
        if data is None:
            return None
        if isinstance(data, dict):
            return {name: np.asarray(values) for name, values in data.items()}
        if hasattr(data, "to_polars") and hasattr(data, "keys"):
            return {name: data[name] for name in data.keys()}
        if _is_polars_frame(data):
            return {col: data[col].to_numpy() for col in data.columns}
        raise TypeError(f"Unsupported data type for numpy conversion: {type(data)!r}")

    def _candles_per_trading_day(self, timeFrame):
        if timeFrame == "D":
            return 1
        try:
            timeframe = int(timeFrame)
        except (TypeError, ValueError):
            timeframe = None
        if self._kind == "mcx":
            timeframe = timeframe if timeframe and timeframe > 0 else 1
            stamps = (
                getattr(self._data, "_currentminTimestamps", None)
                if timeframe != 1
                else getattr(self._data, "_currentTimeStamps", None)
            )
            if stamps:
                return max(1, int(len(stamps) / timeframe))
            return max(1, int(870 / timeframe))
        if timeframe is None or timeframe <= 0:
            return 375
        return max(1, int(375 / timeframe))

    def _resolve_history_days(self, dataLength, timeFrame, minCandles, context):
        requested_days = 0 if dataLength in (None, 0) else max(0, int(dataLength))
        if context == "indicator":
            requirements = indicator_requirements.get() or {}
            indicator = requirements.get("indicator")
            if indicator == "prevDaysRange":
                try:
                    required_days = max(0, int(requirements.get("prevDays", 1)))
                except (TypeError, ValueError):
                    required_days = 1
            elif indicator == "pivotpoints":
                required_days = 1
            else:
                try:
                    length = max(minCandles, int(requirements.get("length", minCandles)))
                except (TypeError, ValueError):
                    length = minCandles
                required_days = max(1, -(-length // self._candles_per_trading_day(timeFrame)))
            return max(requested_days, required_days)
        if context == "data":
            sessions = -(-minCandles // self._candles_per_trading_day(timeFrame))
            return max(requested_days, max(1, sessions))
        return requested_days

    def _resolve_history_start_time(self, history_days):
        if history_days <= 0:
            return None
        trading_days = self._data._currentTradingDays or []
        if len(trading_days) >= history_days:
            start_day = trading_days[-history_days]
        elif trading_days:
            start_day = trading_days[0]
        elif self._data.allTradingDays:
            start_day = self._data.allTradingDays[0]
        else:
            start_day = self.currentDay
        day_start = getattr(self._data, "get_day_start_datetime", None)
        if callable(day_start):
            return day_start(start_day)
        return datetime.datetime.combine(start_day, session_start(start_day, self._kind))

    def _resolve_candle_data_symbol(self, dataType, exp, strike, opType, asof, name, symbol):
        if self._kind == "stock":
            if exp is not None:
                self._monthly(exp["expType"])
                self._rank(exp.get("expNo"))
            if symbol:
                return symbol, True
            if dataType in ("spot", "stk", "cash"):
                return self.symbolName, True
            if dataType == "continuous_fut":
                exp = exp or {"expType": "monthly", "expNo": 0}
                self._monthly(exp["expType"])
                return self.symbolName + "-" + "I" * (self._rank(exp.get("expNo")) + 1), True
            exp = exp or {"expType": "monthly", "expNo": 0}
        if symbol is not None:
            return symbol, True
        if dataType == "stk":
            return symbol, True
        if dataType == "atm_straddle":
            expiry = self.getExpiry(**exp)
            return f"{self.symbolName}_ATM_{expiry.strftime('%Y%m%d')}", True
        if dataType == "spot":
            return self._data.underlyingName, True
        if dataType == "fut":
            if exp.get("expType") == "quarterly" and self._kind == "index":
                raise ValueError("expType='quarterly' selects index options, not continuous futures")
            return self._data.getFutSymbol(exp["expNo"]), True
        if dataType != "opt":
            return None, True
        if name in self._fixData and self._fixData.get(name) == {}:
            self._fixData[name] = {
                "symbol": self.getOptSymbol(strike=strike, exp=exp, opType=opType, asof=asof),
                "exp": self.getExpiry(expType=exp["expType"], expNo=self._exp_number(exp)),
            }
            return None, False
        if name in self._fixData:
            if self._fixData[name]["exp"] >= self.currentDay:
                return self._fixData[name]["symbol"], True
            self.reset_data(name)
        return self.getOptSymbol(strike=strike, exp=exp, opType=opType, asof=asof), True

    def getCandleDataSym(
        self,
        dataType=None,
        exp=None,
        dataLength=None,
        strike=None,
        opType=None,
        candleType="candlestick",
        timeFrame=None,
        name=None,
        idx=None,
        asof=None,
        symbol=None,
    ):
        if name not in self.attrNames:
            params = dict(
                dataType=dataType,
                exp=exp,
                dataLength=dataLength,
                strike=strike,
                opType=opType,
                candleType=candleType,
                timeFrame=timeFrame,
                name=name,
                idx=idx,
                asof=asof,
                symbol=symbol,
            )
            self.attrNames[name] = lambda: self.getCandleDataSym(**params)
            return None
        timeFrame = self.timeframe if not timeFrame else timeFrame
        context = current_context.get()
        history_days = self._resolve_history_days(
            dataLength=dataLength, timeFrame=timeFrame, minCandles=50, context=context
        )
        start_time = self._resolve_history_start_time(history_days)
        timeframe = self._data.timeframe if not timeFrame else timeFrame
        fetch_symbol, send = self._resolve_candle_data_symbol(
            dataType=dataType,
            exp=exp,
            strike=strike,
            opType=opType,
            asof=asof,
            name=name,
            symbol=self._aliased(symbol),
        )
        if not send or not fetch_symbol:
            return None
        data = self._data.getCandleData(symbol=fetch_symbol, timeframe=timeframe, startTime=start_time)
        self._report_unfed()
        if data is None:
            return None
        if candleType == "heikenashi":
            data = self.INDICATORS.indicatorsName["heikenashi"](df=data)
        return data

    def register_candle_data(
        self,
        data_type=None,
        exp=None,
        previous_trading_days=None,
        strike_selection=None,
        option_type=None,
        candle_type="candlestick",
        timeframe=None,
        name=None,
        idx=None,
        as_of_time=None,
        symbol=None,
    ):
        return self.getCandleDataSym(
            dataType=data_type,
            exp=exp,
            dataLength=previous_trading_days,
            strike=strike_selection,
            opType=option_type,
            candleType=candle_type,
            timeFrame=timeframe,
            name=name,
            idx=idx,
            asof=as_of_time,
            symbol=symbol,
        )

    def _running_day_symbol(self):
        return self.symbolName if self._kind == "stock" else self._data.underlyingName

    def _with_running_day(self, daily):
        import pandas as pd

        daily = daily.copy()
        daily["running"] = False
        start = datetime.datetime.combine(self.currentDay, datetime.time())
        try:
            data = self.getCandleData(self._running_day_symbol(), startTime=start, timeframe=1)
        except Exception:
            data = None
        if data is None:
            return daily
        import polars as pl

        frame = (
            data.to_polars()
            if hasattr(data, "to_polars")
            else data
            if isinstance(data, pl.DataFrame)
            else pl.DataFrame(data)
        )
        if frame.is_empty() or "datetime" not in frame.columns:
            return daily
        frame = frame.filter(
            (pl.col("datetime").dt.date() == self.currentDay) & (pl.col("datetime") <= self.currentCandle)
        ).sort("datetime")
        if frame.is_empty():
            return daily
        date_value = self.currentDay
        if "date" in daily.columns and pd.api.types.is_datetime64_any_dtype(daily["date"]):
            date_value = pd.Timestamp(self.currentDay)
        row = {column: None for column in daily.columns}
        row.update(
            date=date_value,
            open=float(frame["open"][0]),
            high=float(frame["high"].max()),
            low=float(frame["low"].min()),
            close=float(frame["close"][-1]),
            running=True,
        )
        if "volume" in daily.columns and "volume" in frame.columns:
            row["volume"] = frame["volume"].sum()
        today = pd.DataFrame([row], columns=list(daily.columns) or list(row))
        if daily.empty:
            return today
        return pd.concat([daily, today.astype(daily.dtypes.to_dict(), errors="ignore")], ignore_index=True)

    def getDailyData(self, includeToday=False):
        data = self._data.getDailyData()
        if data is None:
            return None
        import polars as pl

        if not isinstance(data, pl.DataFrame):
            data = pl.DataFrame(data)
        daily = _pandas_frame(data.filter(pl.col("date").cast(pl.Date) < self.currentDay))
        return self._with_running_day(daily) if includeToday else daily

    def get_daily_data(self, include_today=False):
        return self.getDailyData(includeToday=include_today)
