from __future__ import annotations

import copy
import datetime


class StrategyAnalysisMixin:
    def _sync_position_extremes(self, symbol=None):
        timestamp = self._movement_timestamp()
        for pos in self.position:
            if symbol is not None and pos["symbol"] != symbol:
                continue
            if "max_price" not in pos or "min_price" not in pos:
                continue
            try:
                candle_data = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)
            except Exception:
                continue
            if not candle_data:
                continue
            high = candle_data.get("high", candle_data.get("close", pos["entryPrice"]))
            low = candle_data.get("low", candle_data.get("close", pos["entryPrice"]))
            if high is not None and high > pos["max_price"]:
                pos["max_price"] = high
                pos["max_price_time"] = timestamp
            if low is not None and low < pos["min_price"]:
                pos["min_price"] = low
                pos["min_price_time"] = timestamp

    def _market_metadata_value(self, value):
        if value is None:
            return None
        try:
            return round(float(value), self.price_decimals)
        except (TypeError, ValueError):
            return None

    def _snapshot_close(self, symbol):
        try:
            data = self._data.getTimestampData(symbol=symbol, timeframe=1)
        except Exception:
            return None
        if not data:
            return None
        return self._market_metadata_value(
            data.get("close")
        )

    def _straddle_snapshot(self):
        try:
            expiry = self.getExpiry(expType=self._analysis_exp_type(), expNo=0)
        except Exception:
            expiry = None
        if not expiry:
            return {"premium": None, "strike": None}
        try:
            data = self._data.getTimestampData(
                symbol=f"{self.symbolName}_ATM_{expiry.strftime('%Y%m%d')}", timeframe=1
            )
        except Exception:
            return {"premium": None, "strike": None}
        if not data:
            return {"premium": None, "strike": None}
        return {
            "premium": self._market_metadata_value(
                data.get("close")
            ),
            "strike": self._market_metadata_value(data.get("strike")),
        }

    def _market_snapshot_metadata(self, prefix):
        straddle = self._straddle_snapshot()
        fut_symbol = None
        for getter in ("getFutSymbolKey", "getFutSymbol"):
            try:
                fut_symbol = getattr(self._data, getter)(expNo=0)
                break
            except Exception:
                fut_symbol = None
        return {
            f"{prefix}IndiaVix": self._snapshot_close("INDIAVIX"),
            f"{prefix}SpotPrice": self._snapshot_close(self.symbolName),
            f"{prefix}FuturesPrice": self._snapshot_close(fut_symbol) if fut_symbol else None,
            f"{prefix}StraddlePremium": straddle["premium"],
            f"{prefix}StraddleStrike": straddle["strike"],
        }

    def _movement_timestamp(self):
        candle_pos = self._data.getCandlePosition("current")
        if candle_pos is not None:
            return candle_pos + datetime.timedelta(seconds=59)
        return candle_pos

    def _analysis_exp_type(self):
        if self._kind == "index" and self.symbolName in {"NIFTY", "SENSEX"}:
            return "weekly"
        return "monthly"

    def _analysis_dte(self):
        exp_type = self._analysis_exp_type()
        try:
            return self._data.calculateDTE(exp_type, 0)
        except Exception:
            return None

    def _movement_snapshot(self, symbol=None, price=None):
        symbol = symbol or self.symbolName
        candle_pos = self._data.getCandlePosition("current")
        if price is None:
            try:
                data = self._data.getTimestampData(symbol=symbol, timeframe=1)
                if not data:
                    return None
                price = data.get("close")
            except Exception:
                return None
        timestamp = self._movement_timestamp()
        if timestamp is None:
            return None
        return {
            "time": timestamp,
            "date": timestamp.date(),
            "candle": candle_pos,
            "price": self._market_metadata_value(price),
            "market": self._market_snapshot_metadata(prefix=""),
            "dte": self._analysis_dte(),
        }

    def _contract_range(self, symbol, start_time, end_time, start_price, end_price):
        values = [value for value in (start_price, end_price) if value is not None]
        fallback_max = max(values) if values else None
        fallback_min = min(values) if values else None
        try:
            data = self._data.getCandleData(
                symbol=symbol, startTime=start_time, endTime=end_time, timeframe=1
            )
        except Exception:
            return fallback_max, fallback_min
        if data is None:
            return fallback_max, fallback_min
        try:
            if hasattr(data, "is_empty") and data.is_empty():
                return fallback_max, fallback_min
            columns = list(data.columns) if hasattr(data, "columns") else list(data.keys())
            high = data["high"] if "high" in columns else data["close"]
            low = data["low"] if "low" in columns else data["close"]
            return self._market_metadata_value(high.max()), self._market_metadata_value(low.min())
        except Exception:
            return fallback_max, fallback_min

    def _sync_analysis(self):
        self.Analysis["movements"] = self.movements
        self.Analysis["points"] = self.points

    def trackMovement(
        self, tag, symbol=None, action=None, price=None, candle="current", key=None, metadata=None
    ):
        symbol = symbol or self.symbolName
        movement_key = key or f"{tag}:{symbol}"
        if action is None:
            action = "end" if movement_key in self._movement_tracker else "start"
        action = str(action).lower()
        if action in {"open", "begin"}:
            action = "start"
        elif action in {"close", "stop", "finish"}:
            action = "end"
        snapshot = self._movement_snapshot(symbol=symbol, price=price)
        if snapshot is None:
            return None
        if action == "start":
            record = {
                "tag": tag,
                "symbol": symbol,
                "startTime": snapshot["time"],
                "startDate": snapshot["date"],
                "startCandle": snapshot["candle"],
                "startPrice": snapshot["price"],
                "DTE": snapshot["dte"],
                "startMetadata": snapshot["market"],
                "metadata": copy.deepcopy(metadata) if metadata else {},
            }
            self._movement_tracker[movement_key] = record
            return record
        if action != "end":
            raise ValueError("trackMovement action must be 'start', 'end', or None")
        record = self._movement_tracker.pop(movement_key, None)
        if not record:
            return None
        start_price = record["startPrice"]
        end_price = snapshot["price"]
        movement = (
            round(end_price - start_price, self.price_decimals)
            if start_price is not None and end_price is not None
            else None
        )
        movement_pct = (
            round(((end_price - start_price) / start_price) * 100, 4)
            if start_price not in (None, 0) and end_price is not None
            else None
        )
        start_meta = record.get("startMetadata", {})
        end_meta = snapshot["market"]
        max_point, min_point = self._contract_range(
            symbol=record["symbol"],
            start_time=record["startCandle"],
            end_time=snapshot["candle"],
            start_price=start_price,
            end_price=end_price,
        )
        row = {
            "tag": record["tag"],
            "symbol": record["symbol"],
            "startTime": record["startTime"],
            "startDate": record["startDate"],
            "startPrice": start_price,
            "startPoint": start_price,
            "endTime": snapshot["time"],
            "endDate": snapshot["date"],
            "endPrice": end_price,
            "endPoint": end_price,
            "maxPoint": max_point,
            "minPoint": min_point,
            "DTE": record.get("DTE"),
            "movement": movement,
            "movementPct": movement_pct,
            "durationMinutes": round((snapshot["time"] - record["startTime"]).total_seconds() / 60, 2),
            "startSpotPrice": start_meta.get("SpotPrice"),
            "endSpotPrice": end_meta.get("SpotPrice"),
            "startFuturesPrice": start_meta.get("FuturesPrice"),
            "endFuturesPrice": end_meta.get("FuturesPrice"),
            "startStraddlePremium": start_meta.get("StraddlePremium"),
            "endStraddlePremium": end_meta.get("StraddlePremium"),
            "startStraddleStrike": start_meta.get("StraddleStrike"),
            "endStraddleStrike": end_meta.get("StraddleStrike"),
            "startIndiaVix": start_meta.get("IndiaVix"),
            "endIndiaVix": end_meta.get("IndiaVix"),
            "metadata": record.get("metadata", {}),
        }
        if metadata:
            row["metadata"].update(copy.deepcopy(metadata))
        self.movements.append(row)
        self._sync_analysis()
        return row

    def addPoint(self, tag, symbol=None, point=None, price=None, candle="current", remark=""):
        remark = self._trim_remark(remark)
        symbol = symbol or self.symbolName
        value = point if point is not None else price
        snapshot = self._movement_snapshot(symbol=symbol, price=value)
        if snapshot is None:
            return None
        value = snapshot["price"]
        market = snapshot["market"]
        row = {
            "tag": tag,
            "symbol": symbol,
            "datetime": snapshot["time"],
            "date": snapshot["date"],
            "point": value,
            "pointValue": value,
            "DTE": snapshot["dte"],
            "spotPrice": market.get("SpotPrice"),
            "futuresPrice": market.get("FuturesPrice"),
            "straddlePremium": market.get("StraddlePremium"),
            "straddleStrike": market.get("StraddleStrike"),
            "indiaVix": market.get("IndiaVix"),
            "remark": remark,
        }
        self.points.append(row)
        self._sync_analysis()
        return row

    @property
    def mtm(self):
        booked = sum(trade["pnl"] for trade in self.intradayTrades)
        open_pnl = []
        for pos in self.position:
            try:
                data = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)
                if data and "close" in data:
                    price = data["close"]
                    open_pnl.append(
                        (pos["entryPrice"] - price) * pos["qty"]
                        if pos["transactionType"] == "sell"
                        else (price - pos["entryPrice"]) * pos["qty"]
                    )
            except Exception:
                continue
        return booked + sum(open_pnl)

    def recordMTM(self):
        if not self.position:
            return
        try:
            self.daywiseMTM.setdefault(str(self.currentDay), []).append(
                {"timestamp": self.currentCandle, "mtm": round(self.mtm, 2)}
            )
        except Exception:
            pass

    @property
    def old_mtm(self):
        entry_times = sorted(pos["entryTime"] for pos in self.position)
        earlier = [trade["pnl"] for trade in self.trades if trade["entryTime"] >= entry_times[0]]
        return self.mtm + sum(earlier)

    @property
    def open_mtm(self):
        open_pnl = []
        for pos in self.position:
            price = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)["close"]
            open_pnl.append(
                (pos["entryPrice"] - price) * pos["qty"]
                if pos["transactionType"] == "sell"
                else (price - pos["entryPrice"]) * pos["qty"]
            )
        return sum(open_pnl)
