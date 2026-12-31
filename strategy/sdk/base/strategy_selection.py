from __future__ import annotations

import copy
import datetime

from strategy.sdk.base.strategy_common import DELTA_PICKS, PREMIUM_PICKS
from strategy.sdk.base.support import CASH_CLOSE, calendar_dte, resolve_asof

_BY_MONEYNESS = {"strike": False, "moneyness": False, "moneyness fut": True}
_BY_CHAIN = ((PREMIUM_PICKS, "_strikeBasedonPremium"), (DELTA_PICKS, "_strikeBasedonDelta"))
_UNLISTED_EXPIRY = "that expiry isn't listed or streamed"
_NO_SYNTHETIC = "Synthetic futures price unavailable for {name} {expiry} at {stamp}"
_SYMBOL_MISSING = (
    "Symbol not found: getOptSymbol found no {name} {side} option for {words}{clock}; {reason}. "
    "It returned None, so legs that need it weren't added."
)
_ONE_MINUTE = datetime.timedelta(minutes=1)
_EXPIRY_TEXT_WIDTH = 7


def _on_grid(price, step):
    return round(price / step, 0) * step


def _moneyness_word(steps):
    if steps == 0:
        return "atm"
    return f"{'otm' if steps < 0 else 'itm'}{abs(steps)}"


def _synthetic_close(strategy, expiry, stamp, error, field="close"):
    price = strategy._data.dataFetch.synthetic_futures_price(exp=expiry, timestamp=stamp, field=field)
    if price is None:
        raise error(_NO_SYNTHETIC.format(name=strategy.symbolName, expiry=expiry, stamp=stamp))
    return price


def _mcx_atm(strategy, position, step, asof):
    expiry = strategy.getExpiry(expType="monthly", expNo=0)
    finder = getattr(strategy._data.dataFetch, "synthetic_strikewithmoneyness", None)
    if callable(finder):
        strike = finder(exp=expiry, side="CE", moneyness="atm", timestamp=asof or strategy.currentCandle)
        if strike is not None and strike is not False:
            return strike
    row = strategy._data.getTimestampData(
        strategy._data.underlyingName, position=position, ts=asof, timeframe=1
    )
    return row["close"]


def _stock_atm(strategy, position, step, asof):
    if strategy._uses_synthetic_moneyness(asof or strategy.currentCandle):
        stamp = asof or strategy._data.getCandlePosition(position)
        return strategy.getStrike(strategy._cas_reference_price(strategy.getExpiry(), stamp, "close"), step)
    quote = strategy.getTimestampData(strategy.symbolName, position=position, ts=asof, timeframe=1)
    if not quote:
        raise LookupError("No cash quote for stock ATM selection")
    return strategy.getStrike(quote["close"], step)


def _listed_atm(strategy, position, step, asof):
    step = strategy._data.strikeDiff if step is None else step
    if strategy._uses_synthetic_moneyness(asof or strategy.currentCandle):
        expiry = strategy.getExpiry(expType=strategy._analysis_exp_type(), expNo=0)
        stamp = asof or strategy._data.getCandlePosition(position)
        price = _synthetic_close(strategy, expiry, stamp, ValueError)
    else:
        moment = {"ts": asof} if asof else {"position": position}
        price = strategy._data.getTimestampData(strategy._data.underlyingName, **moment, timeframe=1)["close"]
    return _on_grid(price, step)


_ATM_BY_KIND = {"mcx": _mcx_atm, "stock": _stock_atm}


def _stock_reference(strategy, expiry, stamp, use_fut):
    if not use_fut and strategy._uses_synthetic_moneyness(stamp):
        return strategy._cas_reference_price(expiry, stamp)
    source = strategy._data.getFutSymbol(0) if use_fut else strategy.symbolName
    quote = strategy.getTimestampData(symbol=source, ts=stamp, timeframe=1)
    if not quote or "close" not in quote:
        raise LookupError(f"No {source} reference quote at {stamp}")
    return quote["close"]


def _stock_by_moneyness(strategy, selection, expiry, side, asof, use_fut):
    wanted = selection["at"]
    if isinstance(wanted, int):
        wanted = _moneyness_word(wanted)
    now = strategy.currentCandle
    stamp = min(asof, now) if asof else now
    reference = _stock_reference(strategy, expiry, stamp, use_fut)
    strike = strategy._data.dataFetch.strikewithmoneyness(reference, side, expiry, wanted, stamp)
    if strike is False:
        raise LookupError(f"No {side} strike for {expiry} at {stamp}")
    return strategy.contructOptionSymbol(side, expiry, strike=strike)


def _listed_reference(strategy, expiry, asof, stamp, use_fut):
    if use_fut:
        future = strategy._data.getFutSymbol(expNo=0)
        return strategy.getTimestampData(symbol=future, ts=asof or None, timeframe=1)["close"]
    if strategy._uses_synthetic_moneyness(stamp):
        return _synthetic_close(strategy, expiry, stamp, ValueError)
    return strategy.getTimestampData(strategy._data.underlyingName, ts=asof or None, timeframe=1)["close"]


def _chosen_symbol(strategy, by, selection, expiry, side, asof):
    if by in _BY_MONEYNESS:
        return strategy.symbol_with_moneyness(
            strike=copy.deepcopy(selection), exp=expiry, opType=side, asof=asof, use_fut=_BY_MONEYNESS[by]
        )
    for picks, finder in _BY_CHAIN:
        if by in picks:
            return getattr(strategy._data, finder)(
                exp=expiry, premium=float(selection["at"]), side=side, approximate=picks[by], ts=asof
            )
    return None


class StrategySelectionMixin:
    @property
    def getLotSize(self):
        return self._data.getLotSize()

    @property
    def strikeDiff(self):
        return self._data.strikeDiff

    @property
    def expiries(self):
        return self._data._expiries

    @property
    def prevexpiries(self):
        fill = getattr(self._data, "_fill_previous", None)
        if callable(fill):
            fill()
        return self._data._prev_expiries

    @staticmethod
    def _monthly(expType):
        if expType != "monthly":
            raise ValueError("Stock F&O supports expType='monthly' only")

    @staticmethod
    def _rank(expNo):
        if expNo is None:
            return 0
        if type(expNo) is not bool and isinstance(expNo, int) and 0 <= expNo <= 2:
            return int(expNo)
        raise ValueError("Stock monthly expNo must be 0, 1 or 2")

    def _default_expiry(self):
        weekly = self._kind == "index" and self.symbolName in {"NIFTY", "SENSEX"}
        return {"expType": "weekly" if weekly else "monthly", "expNo": 0}

    def _exp_number(self, exp):
        if self._kind == "index" and exp.get("expType") == "quarterly":
            return 0
        return int(exp.get("expNo") or 0)

    def _expiry_words(self, exp):
        if isinstance(exp, dict):
            rank = int(exp.get("expNo") or 0)
            return f"the {exp.get('expType')} expiry with expNo {rank}"
        if isinstance(exp, datetime.date):
            return f"the {exp:%d %b %Y} expiry"
        return "that expiry"

    def _no_option_symbol(self, exp, opType, stamp, code, reason):
        words = self._expiry_words(exp)
        reported = self.__dict__.setdefault("_missing_symbols", set())
        key = (self.currentDay, words, code)
        if key in reported:
            return
        reported.add(key)
        clock = f" at {stamp:%H:%M}" if isinstance(stamp, datetime.datetime) else ""
        text = _SYMBOL_MISSING.format(
            name=self.symbolName, side=opType, words=words, clock=clock, reason=reason
        )
        self._log(text, "warning", update=f"symbol:{words}:{code}")

    def _uses_synthetic_moneyness(self, raw_timestamp):
        probe = getattr(self._data, "uses_synthetic_moneyness", None)
        if callable(probe):
            return bool(probe(raw_timestamp))
        if self._kind == "mcx" or raw_timestamp is None:
            return False
        moment = raw_timestamp + _ONE_MINUTE
        day = raw_timestamp.date()
        try:
            end = self._data.session_end(day)
        except Exception:
            end = None
        return end is not None and datetime.datetime.combine(day, CASH_CLOSE) <= moment < end

    def _cas_reference_price(self, expiry, timestamp, field_name="close"):
        return _synthetic_close(self, expiry, timestamp, LookupError, field_name)

    def _strike_text(self, strike):
        if self._kind == "stock":
            return self._data.dataFetch._format_strike_component(strike)
        return str(int(strike))

    def getExpiry(self, expType="monthly", expNo=None, underlying=None):
        self._check_underlying(underlying)
        if self._kind != "stock":
            return self._data.getExpiry(expType=expType, expNo=expNo)
        self._monthly(expType)
        return self._data.getExpiry(expType, 0 if expNo is None else expNo)

    def getFromExpiry(self, expType):
        return self._data.getPrevExpiry(expType)

    def calculateDTE(self, expType, expNo, underlying=None):
        self._check_underlying(underlying)
        return self._data.calculateDTE(expType=expType, expNo=expNo)

    def calculateCalendarDTE(self, expType, expNo, underlying=None):
        self._check_underlying(underlying)
        return calendar_dte(self._data.getExpiry(expType=expType, expNo=expNo), self.currentDay)

    def calculateDFE(self, expType):
        return self._data.calculateDFE(expType=expType)

    def getFutSymbol(self, expNo):
        return self._data.getFutSymbol(expNo=expNo)

    def getStrike(self, ltp, strikeDiff=None):
        kind = self._kind
        if kind == "mcx":
            return ltp
        if strikeDiff is None:
            if kind == "stock":
                return self._data.dataFetch.strikewithmoneyness(
                    ltp, "CE", self.getExpiry(), "atm", self.currentCandle
                )
            strikeDiff = self._data.strikeDiff
        return _on_grid(ltp, strikeDiff)

    def getATM(self, candlePosition="current", strikeDiff=None, asof=None, underlying=None):
        self._check_underlying(underlying)
        pick = _ATM_BY_KIND.get(self._kind, _listed_atm)
        asof = resolve_asof(asof, self.currentDay, self.currentCandle)
        return pick(self, candlePosition, strikeDiff, asof)

    def contructOptionSymbol(self, optype, expiry, symbolName=None, strike=None):
        if not strike and self._kind != "stock":
            strike = self.getATM()
        stem = (symbolName or self.symbolName) + expiry.strftime("%d%b%y").upper()
        return stem + self._strike_text(strike) + optype

    def round_strike_in_symbol(self, symbol, base=100):
        stock = self._kind == "stock"
        if stock and base <= 0:
            raise ValueError("Strike rounding base must be positive")
        cut = len(self.symbolName if stock else self.underlyingName) + _EXPIRY_TEXT_WIDTH
        middle = symbol[cut:-2]
        if stock:
            text = self._data.dataFetch._format_strike_component(round(float(middle) / base) * base)
        else:
            text = str(round(int(middle) / base) * base)
        return symbol[:cut] + text + symbol[-2:]

    def symbol_with_moneyness(self, strike, exp, opType, asof=None, use_fut=False):
        kind = self._kind
        if kind == "stock":
            return _stock_by_moneyness(self, copy.deepcopy(strike), exp, opType, asof, use_fut)
        if isinstance(strike.get("at"), int):
            strike["at"] = _moneyness_word(strike["at"])
        stamp = asof or self.currentCandle
        reference = None if kind == "mcx" else _listed_reference(self, exp, asof, stamp, use_fut)
        resolved = self._data.dataFetch.strikewithmoneyness(
            ltp=reference, side=opType, exp=exp, moneyness=strike["at"], timestamp=asof or self.currentCandle
        )
        if resolved is False:
            return False
        return self.contructOptionSymbol(optype=opType, expiry=exp, strike=resolved)

    def getOptSymbol(self, strike, exp, opType, asof=None):
        kind = self._kind
        if kind == "stock":
            self._monthly(exp["expType"])
            self._rank(exp.get("expNo"))
            if strike["by"] == "strike":
                return self.contructOptionSymbol(opType, self.getExpiry(**exp), strike=strike["at"])
        roundoff = strike.get("roundoff")
        asof = resolve_asof(asof, self.currentDay, self.currentCandle)
        rank = 0 if kind == "index" and exp["expType"] == "quarterly" else int(exp.get("expNo") or 0)
        expiry = self.getExpiry(expType=exp["expType"], expNo=rank)
        by = strike["by"]
        symbol = _chosen_symbol(self, by, strike, expiry, opType, asof)
        if symbol:
            return symbol if roundoff is None else self.round_strike_in_symbol(symbol, roundoff)
        if expiry:
            code = "strike"
            reason = f"no strike of {self._expiry_words(expiry)} matched {by} {strike.get('at')} with a price"
        else:
            code, reason = "expiry", _UNLISTED_EXPIRY
        self._no_option_symbol(exp, opType, self.currentCandle, code, reason)
        return symbol

    def get_atm_strike(self, candle_position="current", strike_difference=None, as_of_time=None):
        return self.getATM(candlePosition=candle_position, strikeDiff=strike_difference, asof=as_of_time)

    def round_price_to_strike(self, price, strike_difference=None):
        return self.getStrike(ltp=price, strikeDiff=strike_difference)

    def build_option_symbol(self, option_type, exp, symbol_name=None, strike=None):
        return self.contructOptionSymbol(
            optype=option_type, expiry=exp, symbolName=symbol_name, strike=strike
        )

    def get_expiry_date(self, expiry_type, expiry_number=None):
        return self.getExpiry(expType=expiry_type, expNo=expiry_number)

    def get_previous_expiry_date(self, expiry_type):
        return self.getFromExpiry(expType=expiry_type)

    def get_futures_symbol(self, expiry_number):
        return self.getFutSymbol(expNo=expiry_number)

    def get_option_symbol(self, strike_selection, exp, option_type, as_of_time=None):
        return self.getOptSymbol(strike=strike_selection, exp=exp, opType=option_type, asof=as_of_time)

    def calculate_days_to_expiry(self, expiry_type, expiry_number):
        return self.calculateDTE(expType=expiry_type, expNo=expiry_number)

    def calculate_calendar_days_to_expiry(self, expiry_type, expiry_number):
        return self.calculateCalendarDTE(expType=expiry_type, expNo=expiry_number)

    def calculate_days_from_expiry(self, expiry_type):
        return self.calculateDFE(expType=expiry_type)
