from __future__ import annotations

import copy
import datetime as dt
import math
import uuid

import numpy as np

from strategy.sdk.base.strategy import DIRECT_PREFIX, Strategy, current_context
from strategy.sdk.base.support import asof_moment
from strategy.sdk.delta.delta_contracts import (
    daily_cycle_expiry,
    display_symbol,
    expiry_exit_candle,
    ist_naive,
    matches,
    option_symbol,
    parse_symbol,
    resolve_quantity,
    try_parse,
    units,
)
from strategy.sdk.delta.delta_leg import DeltaLegHandler, Hidden, contract_fields, visible
from strategy.sdk.legs import leg as base_leg
from strategy.sdk.legs.client import LegError
from strategy.sdk.legs.leg import MINUTE
from strategy.sdk.technicals.indicators import Indicators
from strategy.sdk.technicals.indicators_volume import validate_length

PRICE_PLACES = 4
PNL_PLACES = 8
DAILY = {"expType": "daily", "expNo": 0}
COMBINED_FIELDS = ("open", "close", "delta", "gamma", "theta", "vega", "iv", "volume", "oi")
NO_SYMBOLS = []
DEFAULT_STRIKE_SELECTION = copy.deepcopy(base_leg.DEFAULT_STRIKE_SELECTION)
DEFAULT_EXPIRY = copy.deepcopy(base_leg.DEFAULT_EXPIRY)
DEFAULT_TARGET = copy.deepcopy(base_leg.DEFAULT_TARGET)
DEFAULT_SL = copy.deepcopy(base_leg.DEFAULT_SL)
DEFAULT_TRAIL = copy.deepcopy(base_leg.DEFAULT_TRAIL)
DEFAULT_REENTRY_TG = copy.deepcopy(base_leg.DEFAULT_REENTRY_TG)
DEFAULT_REENTRY_SL = copy.deepcopy(base_leg.DEFAULT_REENTRY_SL)
DEFAULT_WAIT = copy.deepcopy(base_leg.DEFAULT_WAIT)
LIVE_ATTRIBUTES = ("legs", "run")
_classes: dict[type, type] = {}


def delta_class(cls):
    if issubclass(cls, DeltaStrategy):
        return cls
    if cls is Strategy:
        return DeltaStrategy
    found = _classes.get(cls)
    if found is None:
        namespace = {"__module__": cls.__module__, "__qualname__": cls.__qualname__}
        found = type(cls)(cls.__name__, (cls, DeltaStrategy), namespace)
        _classes[cls] = found
    return found


def delta_pcr(chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
    expiry = expiry() if callable(expiry) else expiry
    if expiry is not None:
        if isinstance(expiry, str) and len(expiry) > 10:
            expiry = dt.datetime.fromisoformat(expiry)
        if not isinstance(expiry, dt.datetime):
            raise ValueError("Delta PCR expiry requires date and exact expiry time")
        expiry = ist_naive(expiry)
    if field not in {"oi", "volume"}:
        raise ValueError("PCR field must be oi or volume")
    for bound in (strike_min, strike_max):
        if bound is not None and (
            isinstance(bound, bool)
            or not isinstance(bound, (int, float))
            or not math.isfinite(bound)
            or bound < 0
        ):
            raise ValueError("PCR strike bounds must be finite and non-negative")
    if strike_min is not None and strike_max is not None and strike_min > strike_max:
        raise ValueError("strike_min must not exceed strike_max")
    chain = chain() if callable(chain) else chain
    totals, counts, missing = {"CE": 0.0, "PE": 0.0}, {"CE": 0, "PE": 0}, 0
    for symbol, quote in chain.items():
        parsed = try_parse(symbol)
        if parsed is None:
            continue
        asset, exp, strike, side = parsed
        if side not in counts or asset != underlying or (expiry is not None and exp != expiry):
            continue
        if (strike_min is not None and strike < strike_min) or (
            strike_max is not None and strike > strike_max
        ):
            continue
        counts[side] += 1
        value = quote.get(field)
        if value is None or math.isnan(value):
            missing += 1
            totals[side] = math.nan
        elif not math.isfinite(value) or value < 0:
            raise ValueError("PCR quantities must be finite and non-negative")
        else:
            totals[side] += value
    valid = counts["CE"] and counts["PE"] and not missing and totals["CE"] > 0
    return {
        "PCR": totals["PE"] / totals["CE"] if valid else math.nan,
        "put_total": totals["PE"],
        "call_total": totals["CE"],
        "put_contracts": counts["PE"],
        "call_contracts": counts["CE"],
        "missing_contracts": missing,
    }


class DeltaIndicators(Indicators):
    _session_kind = "delta"

    def sma(self, close, length, offset=None):
        close = close() if callable(close) else close
        values = np.asarray(close.to_numpy() if hasattr(close, "to_numpy") else close, dtype=np.float64)
        if values.ndim == 1 and np.isnan(values).any():
            length = validate_length(length)
            import pandas as pd

            return pd.Series(values).rolling(length, min_periods=length).mean().to_numpy()
        return super().sma(close, length, offset)

    def realized_volatility(self, close, length=20, annualization=365):
        return super().realized_volatility(close, length, annualization)

    def pcr(self, chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
        return delta_pcr(chain, underlying, expiry, field, strike_min, strike_max)


class DeltaStrategy(Strategy):
    leg_handler_class = DeltaLegHandler
    price_decimals = PRICE_PLACES
    log = Hidden()
    lotSize = Hidden()
    use = Hidden()
    primarySymbol = Hidden()
    underlyings = Hidden()
    next_quarterly_results = Hidden()
    last_quarterly_results = Hidden()
    days_to_quarterly_results = Hidden()
    days_since_quarterly_results = Hidden()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in LIVE_ATTRIBUTES:
            self.__dict__.pop(name, None)
        self.INDICATORS = DeltaIndicators()

    def __dir__(self):
        return visible(self, super().__dir__())

    def _clock(self):
        return self.currentCandle + MINUTE

    def _units(self, lots, lot_size):
        return units(lots, lot_size)

    def _receive(self, snapshot, leg=None, rebuild=True):
        if snapshot and snapshot.get("symbol"):
            symbol = self._data.strategy_symbol(snapshot["symbol"])
            if symbol != snapshot["symbol"]:
                snapshot = {**snapshot, "symbol": symbol}
        return super()._receive(snapshot, leg=leg, rebuild=rebuild)

    def _execution_block(self, segment):
        block = super()._execution_block(segment)
        block["product"] = "CARRYFORWARD"
        return block

    def _stale_legs(self, today):
        return [
            leg_id
            for leg_id, leg in self._Legs.items()
            if leg.state in ("DONE", "NA") and leg_id not in today
        ]

    def addLeg(self, *args, **kwargs):
        if self._reject_order_in_new_day("addLeg"):
            return None
        previous = self._Legs.get(kwargs.get("legID"))
        if previous is not None:
            kwargs.setdefault("segment", previous.segment)
            kwargs.setdefault("autoRollover", previous.autoRollover)
        if len(args) < 7:
            kwargs.setdefault("expiry", dict(DAILY))
        return self._delta_leg(*args, **copy.deepcopy(kwargs, {id(self): self}))

    def _delta_leg(
        self,
        transactionType,
        optionType,
        qty=None,
        lots=None,
        symbol=None,
        strikeSelection=DEFAULT_STRIKE_SELECTION,
        expiry=DEFAULT_EXPIRY,
        target=DEFAULT_TARGET,
        SL=DEFAULT_SL,
        trailSL=DEFAULT_TRAIL,
        reEntryTg=DEFAULT_REENTRY_TG,
        reEntrySL=DEFAULT_REENTRY_SL,
        waitTrade=DEFAULT_WAIT,
        segment="OPT",
        entryValidity="DAY",
        squareoff="this | all | [1,3,4]",
        remark="Entrying Leg",
        tag="",
        legID=None,
        legName=None,
        autoRollover=False,
        *,
        quantity=None,
        **kwargs,
    ):
        return self._add_leg(
            transactionType,
            optionType,
            qty,
            lots,
            symbol,
            strikeSelection,
            expiry,
            target,
            SL,
            trailSL,
            reEntryTg,
            reEntrySL,
            waitTrade,
            segment,
            entryValidity,
            squareoff,
            remark,
            tag,
            legID,
            legName,
            autoRollover,
            quantity,
            kwargs,
        )

    addLeg.__wrapped__ = _delta_leg

    def _asof(self, asof):
        ceiling = self.currentCandle
        if isinstance(asof, dt.datetime):
            return min(ist_naive(asof), ceiling)
        moment = asof_moment(asof, self.currentDay)
        if moment is None:
            return ceiling
        return min(moment - MINUTE, ceiling)

    def _given_asof(self, asof):
        return asof_moment(asof, self.currentDay) is not None

    def _missing_expiry(self, exp, stamp):
        data = self._data
        if isinstance(exp, dt.datetime):
            wanted = ist_naive(exp)
        else:
            kind = exp.get("expType") or "daily"
            rank = int(exp.get("expNo") or 0)
            if kind == "daily":
                wanted = daily_cycle_expiry(stamp, rank)
            else:
                listed = sorted(e for e in data._index().by_expiry if stamp < e and matches(e, kind))
                wanted = listed[rank] if rank < len(listed) else None
        streamed = ", ".join(f"{e:%d %b}" for e in data.listings() if e > stamp) or "none"
        if wanted is None or wanted not in data._index().by_expiry:
            return "expiry", f"Delta lists no such expiry now (expiries with prices today: {streamed})"
        return "not_streamed", (
            f"Delta lists the {wanted:%d %b %Y} expiry, but its options aren't streamed, so they have no "
            f"prices (expiries with prices today: {streamed}). Add it in Connections → Streaming"
        )

    def getOptSymbol(self, strike, exp, opType, asof=None):
        stamp = self._asof(asof)
        if isinstance(exp, dt.datetime):
            expiry = ist_naive(exp)
        else:
            expiry = self._data._select_expiry(timestamp=stamp if self._given_asof(asof) else None, **exp)
        if not expiry:
            self._no_option_symbol(exp, opType, stamp, *self._missing_expiry(exp, stamp))
            return None
        if stamp >= expiry_exit_candle(expiry):
            self._no_option_symbol(
                exp,
                opType,
                stamp,
                "expired",
                f"the {expiry:%d %b %Y} expiry takes no entries from {expiry_exit_candle(expiry):%H:%M}",
            )
            return None
        if opType not in {"CE", "PE"}:
            raise ValueError("Only calls and puts are tradable Delta options")
        by, value = strike["by"], strike["at"]
        fetch = self._data.dataFetch
        if by == "strike":
            selected = float(value)
        elif by in {"moneyness", "moneyness fut"}:
            reference = fetch.synthetic_futures_price(expiry, stamp)
            if reference is None:
                self._no_option_symbol(
                    exp,
                    opType,
                    stamp,
                    "no_reference",
                    f"the {expiry:%d %b %Y} options have no prices at {stamp:%H:%M} to work out the ATM strike",
                )
                return None
            selected = fetch.strikewithmoneyness(reference, opType, expiry, value, stamp)
        elif by.startswith(("premium ", "delta ")):
            kind, comparison = by.split(" ", 1)
            target = float(value)
            if not math.isfinite(target) or (kind == "delta" and abs(target) > 1):
                raise ValueError("Strike selection requires a finite premium or a delta between -1 and 1")
            mode = {"near": "near", "above": ">", "below": "<"}.get(comparison)
            if mode is None:
                raise ValueError("Invalid Delta strike selection")
            symbol = fetch._symbolwithPremium(
                stamp, expiry, target, opType, mode, "close" if kind == "premium" else "delta"
            )
            selected = parse_symbol(symbol)[2] if symbol else None
        else:
            raise ValueError(f"Unsupported Delta strike selection: {by}")
        if selected is None:
            self._no_option_symbol(
                exp,
                opType,
                stamp,
                "no_strike",
                f"no {expiry:%d %b %Y} {opType} strike matched {by} {value} with a price at {stamp:%H:%M}",
            )
            return None
        if strike.get("roundoff") is not None:
            base = float(strike["roundoff"])
            if not math.isfinite(base) or base <= 0:
                raise ValueError("Strike rounding base must be positive")
            selected = round(selected / base) * base
        symbol = option_symbol(self.symbolName, expiry, selected, opType)
        if fetch.fetchTimeStamp(stamp, symbol):
            return symbol
        self._no_option_symbol(exp, opType, stamp, "no_price", f"{symbol} has no price at {stamp:%H:%M}")
        return None

    def symbol_with_moneyness(self, strike, exp, opType, asof=None, use_fut=False):
        return self.getOptSymbol({**strike, "by": "moneyness"}, exp, opType, asof)

    def contructOptionSymbol(self, optype, expiry, symbolName=None, strike=None):
        if strike is None and optype in {"CE", "PE"}:
            selected = self.getOptSymbol({"by": "moneyness", "at": 0}, expiry, optype)
            if selected is None:
                return None
            strike = parse_symbol(selected)[2]
        return option_symbol(symbolName or self.symbolName, expiry, strike, optype)

    def getExpiry(self, expType="daily", expNo=None):
        return self._data.getExpiry(expType, expNo)

    def calculateDTE(self, expType="daily", expNo=0):
        return self._data.calculateDTE(expType, expNo)

    def calculateCalendarDTE(self, expType="daily", expNo=0):
        return self.calculateDTE(expType, expNo)

    def calculateDFE(self, expType):
        return self._data.calculateDFE(expType)

    def getFromExpiry(self, expType):
        return self._data.getPrevExpiry(expType)

    def getMultiData(self, symbols=NO_SYMBOLS, position=None, ts=None):
        return self._data.getMultiData(ts=ts, position=position, symbols=symbols)

    @property
    def expiries(self):
        return self._data.dataFetch.sorted_exp(self._clock(), self.currentCandle)

    @property
    def prevexpiries(self):
        return self._data.dataFetch.get_prev_exps(self._clock())

    def round_strike_in_symbol(self, symbol, base=100):
        asset, expiry, strike, side = parse_symbol(symbol)
        if isinstance(base, bool) or not math.isfinite(base) or base <= 0:
            raise ValueError("Strike rounding base must be positive")
        if side not in {"CE", "PE"}:
            raise ValueError("Only an actual option symbol has a strike to round")
        return option_symbol(asset, expiry, round(strike / base) * base, side)

    def getATM(self, candlePosition="current", strikeDiff=None, asof=None):
        if candlePosition not in {None, "current"}:
            raise ValueError("Delta ATM is selected on the completed current candle only")
        if strikeDiff is not None:
            raise ValueError("Delta ATM uses the listed strikes; omit strikeDiff")
        stamp = self._asof(asof)
        expiry = self._data._select_expiry("daily", 0, timestamp=stamp if self._given_asof(asof) else None)
        if not expiry:
            return None
        reference = self._data.dataFetch.synthetic_futures_price(expiry, stamp)
        if reference is None:
            return None
        return self._data.dataFetch.strikewithmoneyness(reference, "CE", expiry, timestamp=stamp)

    def getStrike(self, ltp, strikeDiff=None):
        if strikeDiff is not None:
            if isinstance(strikeDiff, bool) or not math.isfinite(strikeDiff) or strikeDiff <= 0:
                raise ValueError("strikeDiff must be finite and positive")
            return round(ltp / strikeDiff) * strikeDiff
        return self._data.dataFetch.strikewithmoneyness(
            ltp, "CE", self.getExpiry("daily", 0), timestamp=self.currentCandle
        )

    def _analysis_exp_type(self):
        return "daily"

    def _straddle_snapshot(self):
        try:
            expiry = self.getExpiry("daily", 0)
        except Exception:
            expiry = None
        symbol = option_symbol(self.symbolName, expiry, None, "ATM") if expiry else None
        quote = self._data.getTimestampData(symbol, timeframe=1) if symbol else None
        quote = quote or {}
        return {
            "premium": quote.get("close"),
            "strike": quote.get("strike"),
            "timestamp": quote.get("datetime"),
            "expiry": expiry,
        }

    def _market_snapshot_metadata(self, prefix):
        price = self._snapshot_close(self._data.underlyingName)
        straddle = self._straddle_snapshot()
        return {
            f"{prefix}PerpetualPrice": price,
            f"{prefix}SpotPrice": price,
            f"{prefix}FuturesPrice": price,
            f"{prefix}StraddlePremium": straddle["premium"],
            f"{prefix}StraddleStrike": straddle["strike"],
            f"{prefix}StraddleTimestamp": straddle["timestamp"],
            f"{prefix}StraddleExpiry": straddle["expiry"],
            "referenceType": "perpetual",
            "pnlCurrency": "USD",
            "quantityUnit": self.symbolName,
        }

    def _movement_snapshot(self, symbol=None, price=None):
        snapshot = super()._movement_snapshot(symbol, price)
        parsed = try_parse(symbol) if symbol else None
        if snapshot and parsed and parsed[1] is not None:
            snapshot["dte"] = self._contract_dte(parsed[1], snapshot["time"])
        return snapshot

    def _sync_analysis(self):
        for rows in (self.points, self.movements):
            if rows:
                row = rows[-1]
                for key in ("indiaVix", "startIndiaVix", "endIndiaVix"):
                    row.pop(key, None)
                if row.get("symbol") and try_parse(row["symbol"]):
                    row["displaySymbol"] = display_symbol(row["symbol"])
        super()._sync_analysis()

    @staticmethod
    def _contract_dte(expiry, stamp):
        return (expiry.date() - stamp.date()).days if expiry and stamp else None

    def _nearest_trade_dte(self, stamp):
        try:
            expiry = self._data._select_expiry("all", 0, timestamp=stamp)
        except Exception:
            return None
        return self._contract_dte(expiry, stamp)

    def _position_row(self, snapshot):
        fresh = snapshot["uid"] not in self._position_rows
        row = super()._position_row(snapshot)
        if fresh:
            parsed = try_parse(row.get("symbol"))
            expiry = parsed[1] if parsed else None
            row["expiry"] = expiry
            row["DTE"] = self._contract_dte(expiry, row["entryTime"])
            row["nearestDTE"] = self._nearest_trade_dte(row["entryTime"])
            row["legID"] = row.get("_leg_id")
            if parsed:
                row["displaySymbol"] = display_symbol(row["symbol"])
        return row

    def _trade_row(self, snapshot, row, lots, qty, entry, price, remark, moment):
        trade = super()._trade_row(snapshot, row, lots, qty, entry, price, remark, moment)
        buy = snapshot.get("side") == "buy"
        sign = 1 if buy else -1
        high = row.get("max_price", entry)
        low = row.get("min_price", entry)
        trade["pnl"] = round(sign * (price - entry) * qty, PNL_PLACES)
        trade["maxPnl"] = round(((high - entry) if buy else (entry - low)) * qty, PNL_PLACES)
        trade["minPnl"] = round(((low - entry) if buy else (entry - high)) * qty, PNL_PLACES)
        expiry = row.get("expiry")
        trade["expiry"] = expiry
        trade["exitDTE"] = self._contract_dte(expiry, moment)
        trade["exitNearestDTE"] = self._nearest_trade_dte(moment)
        trade["pnlCurrency"] = "USD"
        trade["engine"] = "delta"
        trade["quantityUnit"] = self.symbolName
        trade["legID"] = row.get("legID")
        if row.get("displaySymbol"):
            trade["displaySymbol"] = row["displaySymbol"]
        return trade

    def _direct_request(self, symbol, side, lots, lot_size, record, remark, tag):
        fields = contract_fields(self, record, lots)
        return {
            "strategy_id": self._strategy_id,
            "run_id": self._run_id,
            "strategy_name": self._strategy_name,
            "leg_id": f"{DIRECT_PREFIX}{uuid.uuid4().hex}",
            "name": None,
            **fields,
            "side": side,
            "sl": {"isSL": False},
            "target": {"isTarget": False},
            "trail": {"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0},
            "wait": {"isWT": False, "wtOn": "val-up", "wtVal": 0},
            "reentry_sl": {"isReEntry": False},
            "reentry_tg": {"isReEntry": False},
            "squareoff": "this",
            "check": "tick" if self.SLonhighLow else "close",
            "stop_until_ms": self._stop_until_ms(),
            "auto_rollover": False,
            "remark": remark,
            "tag": tag,
            "execution": self._execution_block(fields["segment"]),
        }

    def placeOrder(
        self,
        symbol,
        transactionType,
        qty=None,
        lots=None,
        price=None,
        remark="",
        tag="",
        candle="current",
        tf=None,
        _leg_id=None,
    ):
        if self._reject_order_in_new_day("placeOrder"):
            return False
        asset, expiry, _, kind = parse_symbol(symbol)
        if asset != self.symbolName or kind not in {"CE", "PE", "PERP"}:
            raise ValueError("Only this asset's actual Delta options/perpetual can be traded")
        symbol = asset + "USD" if kind == "PERP" else symbol
        record = self._data.resolve(symbol)
        qty, count = resolve_quantity(asset, qty, lots, record.lot_size)
        if transactionType not in {"buy", "sell"}:
            raise ValueError("transactionType must be buy or sell")
        side = transactionType
        if price is not None and (not math.isfinite(float(price)) or float(price) <= 0):
            raise ValueError("Execution price must be finite and positive")
        self._note_price("placeOrder", price)
        remark = self._trim_remark(remark)
        tag = self._trim_order_tag(tag)
        self._flush_legs(symbol)
        opposite = [
            row
            for row in self.position
            if row["symbol"] == symbol
            and row["transactionType"] != side
            and (_leg_id is None or row.get("_leg_id") == _leg_id)
        ]
        closing = sum(row["lots"] for row in opposite)
        clock = self.currentCandle
        if expiry and count > closing and clock >= expiry_exit_candle(expiry):
            raise ValueError("Cannot open a Delta option in/after its expiry exit window")
        if expiry and clock >= expiry:
            raise LookupError(f"Delta option {symbol} has expired")
        self._sync_position_extremes(symbol=symbol)
        remaining = count
        for row in opposite:
            if not remaining:
                break
            matched = min(remaining, int(row["lots"]))
            uid = row["_uid"]
            if matched >= row["lots"]:
                reply = self._leg_call("exit", uid=uid, remark=remark, reason="strategy")
                mirror = self._mirror_of(uid)
                if mirror is not None:
                    mirror._mark_stopped()
            else:
                self._partial_remarks[uid] = remark
                reply = self._leg_call("partial_exit", uid=uid, lots=matched, remark=remark)
            self._receive(reply.get("leg") or {})
            remaining -= matched
        if remaining:
            request = self._direct_request(symbol, side, remaining, record.lot_size, record, remark, tag)
            self._queue_leg(request, lambda outcome: self._direct_added(symbol, outcome))

    def place_direct_order(
        self,
        symbol,
        side,
        quantity,
        lots=None,
        price=None,
        remark="",
        tag="",
        candle="current",
        timeframe=None,
    ):
        return self.placeOrder(
            symbol=symbol,
            transactionType=side,
            qty=quantity,
            lots=lots,
            price=price,
            remark=remark,
            tag=tag,
            candle=candle,
            tf=timeframe,
        )

    def close_expired_positions(self):
        clock = self.currentCandle
        for row in list(self.position):
            expiry = row.get("expiry")
            if not expiry or clock < expiry_exit_candle(expiry):
                continue
            uid = row.get("_uid")
            mirror = self._mirror_of(uid)
            remark = "Exiting option before Delta settlement"
            if mirror is not None:
                mirror.exitTrade(remark=remark)
                continue
            try:
                reply = self._leg_call("exit", uid=uid, remark=remark, reason="expiry")
            except LegError as exc:
                self._log(f"Exit of {row['symbol']} before settlement not sent: {exc}", "warning")
                continue
            self._receive(reply.get("leg"))

    @property
    def open_mtm(self):
        value = 0.0
        stamp = self._movement_timestamp()
        for pos in self.position:
            if stamp is not None and pos["entryTime"] > stamp:
                continue
            quote = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)
            if not quote or quote.get("close") is None:
                return None
            sign = 1 if pos["transactionType"] == "buy" else -1
            value += (quote["close"] - pos["entryPrice"]) * pos["qty"] * sign
        return value

    @property
    def mtm(self):
        unrealized = self.open_mtm
        if unrealized is None:
            return None
        return sum(trade["pnl"] for trade in self.intradayTrades) + unrealized

    @property
    def old_mtm(self):
        value = self.mtm
        if value is None or not self.position:
            return value
        first_entry = min(pos["entryTime"] for pos in self.position)
        return value + sum(trade["pnl"] for trade in self.trades if trade["entryTime"] >= first_entry)

    def recordMTM(self):
        value = self.mtm
        point = {
            "timestamp": self.currentCandle,
            "mtm": round(value, PNL_PLACES) if value is not None else None,
        }
        series = self.daywiseMTM.setdefault(str(self.currentDay), [])
        if series and series[-1]["timestamp"] == self.currentCandle:
            series[-1] = point
        else:
            series.append(point)

    def _candles_per_trading_day(self, timeFrame):
        return 1 if timeFrame == "D" else max(1, 1440 // int(timeFrame))

    def _resolve_candle_data_symbol(self, dataType, exp, strike, opType, asof, name, symbol):
        if symbol:
            return symbol, True
        if dataType in {"spot", "fut", "perpetual"}:
            if exp and (exp.get("expNo", 0) != 0 or exp.get("expType") not in {None, "daily"}):
                raise ValueError("Delta perpetual data has no expiry selector; omit exp")
            return self._data.underlyingName, True
        exp = dict(DAILY) if exp is None else exp
        if dataType in {"atm_straddle", "synthetic"}:
            expiry = self._data._select_expiry(
                timestamp=self._asof(asof) if self._given_asof(asof) else None, **exp
            )
            side = "ATM" if dataType == "atm_straddle" else "SYN"
            return (option_symbol(self.symbolName, expiry, None, side) if expiry else None), True
        if dataType == "opt":
            strike = {"by": "moneyness", "at": 0} if strike is None else strike
            if name in self._fixData:
                stored = self._fixData[name]
                if stored and stored.get("exp") and stored["exp"] > self._clock():
                    return stored["symbol"], True
                self._fixData[name] = {
                    "symbol": self.getOptSymbol(strike, exp, opType, asof),
                    "exp": self.getExpiry(**exp),
                }
                return self._fixData[name]["symbol"], True
            return self.getOptSymbol(strike, exp, opType, asof), True
        return None, True

    def _derived_history_start(self, data_length, timeframe):
        days = self._resolve_history_days(data_length, timeframe, 50, current_context.get())
        return self._resolve_history_start_time(days)

    def _derived_candle_type(self, frame, candle_type):
        if candle_type == "heikenashi":
            import polars as pl

            if frame.height:
                transformed = self.INDICATORS.heikenashi(frame)
                frame = frame.with_columns(
                    [pl.Series(k, np.asarray(transformed[k])) for k in ("open", "high", "low", "close")]
                )
        elif candle_type != "candlestick":
            raise ValueError("Unsupported candleType")
        return frame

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
        if strike is not None:
            raise ValueError("Delta's getSyntheticFut takes no strike; use getCombinedPremium")
        if name not in self.attrNames:
            args = dict(
                exp=exp,
                dataLength=dataLength,
                candleType=candleType,
                timeFrame=timeFrame,
                name=name,
                idx=idx,
                asof=asof,
            )
            self.attrNames[name] = lambda: self.getSyntheticFut(**args)
            return None
        expiry = self._data._select_expiry(
            timestamp=self._asof(asof) if self._given_asof(asof) else None, **(exp or dict(DAILY))
        )
        if expiry is None:
            return None
        frame = self.getCandleData(
            option_symbol(self.symbolName, expiry, None, "SYN"),
            startTime=self._derived_history_start(dataLength, timeFrame or self.timeframe),
            endTime=self._asof(asof),
            timeframe=timeFrame or self.timeframe,
        )
        if frame is None:
            return None
        if candleType == "candlestick":
            return self._to_numpy_dict(frame)
        return self._to_numpy_dict(self._derived_candle_type(frame.to_polars(), candleType))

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
            args = dict(
                strikes=strikes,
                dataLength=dataLength,
                candleType=candleType,
                idx=idx,
                timeFrame=timeFrame,
                asof=asof,
                name=name,
            )
            self.attrNames[name] = lambda: self.getCombinedPremium(**args)
            return None
        import polars as pl

        fixed = self._fixData.get(name)
        if fixed and all(expiry > self._clock() for expiry in fixed["exp"]):
            strikes = fixed["strikes"]
        legs, operator, resolved, expiries = [], 1, [], []
        for entry in strikes:
            if isinstance(entry, str):
                if entry not in {"ADD", "SUB"}:
                    raise ValueError("Combined premium operator must be ADD or SUB")
                operator = 1 if entry == "ADD" else -1
                resolved.append(entry)
                continue
            symbol = entry.get("symbol") or self.getOptSymbol(
                entry["strike"], entry["exp"], entry["opType"], asof
            )
            if not symbol:
                return None
            _, expiry, _, side = parse_symbol(symbol)
            if side not in {"CE", "PE"}:
                raise ValueError("Combined premium requires actual Delta option legs")
            resolved.append({"symbol": symbol, "opType": side})
            expiries.append(expiry)
            frame = self.getCandleData(
                symbol,
                startTime=self._derived_history_start(dataLength, timeFrame or self.timeframe),
                endTime=self._asof(asof),
                timeframe=timeFrame or self.timeframe,
            )
            if frame is None:
                return None
            data = frame.to_polars()
            for column in COMBINED_FIELDS:
                if column not in data.columns:
                    data = data.with_columns(pl.lit(None, dtype=pl.Float64).alias(column))
            legs.append((data.select("datetime", *COMBINED_FIELDS), operator))
        if not legs:
            return None
        if name in self._fixData:
            self._fixData[name] = {"strikes": resolved, "exp": expiries}
        frame = None
        for index, (leg, _) in enumerate(legs):
            leg = leg.rename({f: f"{f}_{index}" for f in COMBINED_FIELDS})
            frame = leg if frame is None else frame.join(leg, on="datetime", how="inner")
        exprs = [
            sum(pl.col(f"{f}_{i}") * sign for i, (_, sign) in enumerate(legs)).alias(f)
            for f in COMBINED_FIELDS
            if f not in {"iv", "volume", "oi"}
        ]
        exprs += [
            (sum(pl.col(f"iv_{i}") for i in range(len(legs))) / len(legs)).alias("iv"),
            pl.lit(None, dtype=pl.Float64).alias("volume"),
            pl.lit(None, dtype=pl.Float64).alias("oi"),
        ]
        frame = (
            frame.select("datetime", *exprs)
            .with_columns(
                pl.max_horizontal("open", "close").alias("high"),
                pl.min_horizontal("open", "close").alias("low"),
            )
            .sort("datetime")
        )
        frame = self._derived_candle_type(frame, candleType)
        return frame if forSynth else self._to_numpy_dict(frame)

    def register_option_metrics(
        self,
        name,
        expiry_type="daily",
        expiry_number=0,
        ivp_length=252,
        sampling="daily",
        strike_min=None,
        strike_max=None,
        iv_history=None,
    ):
        return super().register_option_metrics(
            name, expiry_type, expiry_number, ivp_length, sampling, strike_min, strike_max, iv_history
        )

    def getATMIVData(
        self,
        timeframe=1,
        expiry_type="daily",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "iv",
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )

    def getIVPData(
        self,
        length=252,
        timeframe=1,
        expiry_type="daily",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "ivp",
            length=length,
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )

    def getPCRData(
        self,
        field="oi",
        timeframe=1,
        expiry_type="daily",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "pcr",
            field=field,
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )


__all__ = ["DeltaIndicators", "DeltaStrategy", "delta_class", "delta_pcr"]
