from __future__ import annotations

import contextvars
import copy
import datetime
import traceback
import uuid
from abc import ABCMeta
from contextlib import contextmanager, nullcontext

from core.scheduling.market_calendar import NSE_EQ, session_end
from strategy.sdk.base.cache import CM
from strategy.sdk.base.strategy_analysis import StrategyAnalysisMixin
from strategy.sdk.base.strategy_callbacks import StrategyCallbacksMixin
from strategy.sdk.base.strategy_clock import StrategyClockMixin
from strategy.sdk.base.strategy_common import (
    DEFAULT_ORDER,
    DELTA_PICKS,
    DIRECT_PREFIX,
    MCX_ORDER_ARGS,
    ORDER_ARGS,
    PREMIUM_PICKS,
    QUARTERLY_RESULTS,
    current_context,
    indicator_requirements,
)
from strategy.sdk.base.strategy_data import StrategyDataMixin
from strategy.sdk.base.strategy_indicators import StrategyIndicatorsMixin
from strategy.sdk.base.strategy_legs import StrategyLegsMixin
from strategy.sdk.base.strategy_metrics import StrategyMetricsMixin
from strategy.sdk.base.strategy_orders import StrategyOrdersMixin
from strategy.sdk.base.strategy_selection import StrategySelectionMixin
from strategy.sdk.base.strategy_sync import StrategyLegSyncMixin
from strategy.sdk.base.support import (
    ANALYTIC_INDICATOR_LENGTHS,
    CASH_CLOSE,
    CONTINUOUS_SUFFIXES,
    DEFAULT_SEGMENT,
    IST,
    VOLUME_INDICATOR_LENGTHS,
    alias_symbol,
    assignable,
    combine_premium_frames,
    contract_dte,
    epoch_ms,
    field,
    is_option_symbol,
    ist_naive,
    nearest_dte,
    parse_date,
    plain_number,
    resolve_asof,
    resolve_quantity_alias,
    session_start,
    stamps_through,
    to_python_datetime,
    validate_length,
    whole,
)
from strategy.sdk.legs.client import EntriesPaused, FakeLegClient, LegError, LegUnavailable
from strategy.sdk.legs.leg import (
    DEFAULT_EXPIRY,
    DEFAULT_REENTRY_SL,
    DEFAULT_REENTRY_TG,
    DEFAULT_SL,
    DEFAULT_STRIKE_SELECTION,
    DEFAULT_TARGET,
    DEFAULT_TRAIL,
    DEFAULT_WAIT,
    EXIT_GRACE,
    MINUTE,
    OPEN_STATES,
    WHOLE_LOTS,
    LegHandler,
)
from strategy.sdk.market.npdata import later_than
from strategy.sdk.market.option_metrics import SymbolOptionMetrics
from strategy.sdk.technicals.indicators import Indicators


class Strategy(
    StrategyCallbacksMixin,
    StrategyLegSyncMixin,
    StrategyLegsMixin,
    StrategyOrdersMixin,
    StrategySelectionMixin,
    StrategyDataMixin,
    StrategyIndicatorsMixin,
    StrategyMetricsMixin,
    StrategyClockMixin,
    StrategyAnalysisMixin,
    metaclass=ABCMeta,
):  # noqa: B024
    leg_handler_class = None
    attrNames = {}

    def __new__(cls, *args, **kwargs):
        data = kwargs.get("_data", args[0] if args else None)
        if getattr(data, "kind", None) == "delta":
            from strategy.sdk.delta.delta_strategy import delta_class

            cls = delta_class(cls)
        return super().__new__(cls)

    def __init__(self, _data, intraday=False, SLonhighLow=True, WTonPos=True, **kwargs):
        self.attrNames = {}
        self._resolvedAttrs = {}
        self._resolvedAttrsCandle = None
        self._data = _data
        self.trades = []
        self.intradayTrades = []
        self.position = []
        self.tradeNo = 0
        self.intraday = intraday
        self._run = False
        self._Legs = {}
        self.SLonhighLow = SLonhighLow
        self.__inputTrigger = True
        self._triggers = []
        self.timeframe = self._data.timeframe
        self.INDICATORS = Indicators()
        self.INDICATORS._session_kind = self._kind
        self.CM = CM
        self._fixData = {}
        self._LegNameDict = {}
        self.WTonPos = WTonPos
        self.actions_all = {}
        self.mode = "LIVE"
        self._continueVars = False
        self.daywiseMTM = {}
        self.movements = []
        self.points = []
        self._movement_tracker = {}
        self.Analysis = {"movements": self.movements, "points": self.points}
        self._combinedPremiumCacheCandle = None
        self._combinedPremiumCache = {}
        self._leg_client = kwargs.get("legs") or FakeLegClient()
        self._run_payload = dict(kwargs.get("run") or {})
        self.legs = self._leg_client
        self.run = self._run_payload
        self._log_sink = kwargs.get("log_sink")
        self._price_decimals = None
        self._option_metrics = None
        self._cycles = {}
        self._cycle_uids = {}
        self._closed_seen = {}
        self._position_rows = {}
        self._partial_remarks = {}
        self._dropped_uids = set()
        self._missing_symbols = set()
        self._settled_uids = set()

    def __repr__(self):
        return str(self.__class__.__name__)

    def __getattr__(self, item):
        if item.startswith("__") and item.endswith("__"):
            raise AttributeError(item)
        if item in self.attrNames:
            current_candle = self._data._currentCandle
            if self._resolvedAttrsCandle != current_candle:
                self._resolvedAttrs = {}
                self._resolvedAttrsCandle = current_candle
            if current_context.get() == "indicator":
                return self.attrNames[item]()
            if item not in self._resolvedAttrs:
                self._resolvedAttrs[item] = self.attrNames[item]()
            return self._resolvedAttrs[item]
        return None

    @property
    def _kind(self):
        return getattr(self._data, "kind", None) or "index"

    @property
    def price_decimals(self):
        if self._price_decimals is not None:
            return self._price_decimals
        return 4 if self._kind == "stock" else 2

    @price_decimals.setter
    def price_decimals(self, value):
        self._price_decimals = value

    @property
    def _strategy_id(self):
        return str(self._run_payload.get("strategy_id", "local"))

    @property
    def _run_id(self):
        return self._run_payload.get("run_id") or ""

    @property
    def _strategy_name(self):
        return self._run_payload.get("name") or self.name

    def log(self, text, level="info"):
        self._log(text, level)

    def _log(self, text, level="info", update=None):
        sink = self.__dict__.get("_log_sink")
        if sink is None:
            print(text)
        elif update:
            sink(str(text), level, update=update)
        else:
            sink(str(text), level)

    def _symbol_scope(self, underlying):
        return nullcontext()

    @assignable
    def primarySymbol(self):
        return self.symbolName

    @assignable
    def underlyings(self):
        return [self.symbolName]

    @contextmanager
    def use(self, symbol):
        if str(self._aliased(symbol)).upper() != str(self.symbolName).upper():
            raise ValueError(f"Unknown underlying '{symbol}'. Available: {[self.symbolName]}")
        yield self

    def _aliased(self, symbol):
        if self._kind != "stock":
            return symbol
        return alias_symbol(symbol, str(self.symbolName).upper())

    def _check_underlying(self, underlying):
        if underlying is not None and str(self._aliased(underlying)).upper() != str(self.symbolName).upper():
            raise ValueError(f"Unknown underlying '{underlying}'. Available: {[self.symbolName]}")

    def lotSize(self, underlying=None):
        self._check_underlying(underlying)
        return self.getLotSize

    @property
    def name(self):
        return self.__class__.__name__

    def runNewDay(self):
        self.attrNames = {}
        self._resolvedAttrs = {}
        self._resolvedAttrsCandle = None
        self.reset_cm()
        self.trades.extend(self.intradayTrades)
        self.intradayTrades = []
        self._run = True
        self.tradeNo = 0
        day = self._data._currentDay
        self._data.set_strikeDiff(day)
        self._data.set_expiries(day)
        self._data.set_currentTradingDays(day)
        self._data.load_day(day)
        self._data.set_currentTimestamps(day)
        self.__inputTrigger = True
        self._settle_final_cycles()
        today = {leg_id for leg_id, leg in self._Legs.items() if self._leg_day(leg) == day}
        if self.intraday:
            dropped = [leg for leg_id, leg in self._Legs.items() if leg_id not in today]
            self._archive_final_cycles(dropped if today else None)
            self._dropped_uids.update(leg._uid for leg in dropped if leg._uid)
            self.position = []
            self._triggers = [trigger for trigger in self._triggers if trigger in today]
            self._Legs = {leg_id: leg for leg_id, leg in self._Legs.items() if leg_id in today}
            self._fixData = {}
            self._keep_leg_names()
            self._rebuild_positions()
        else:
            ids = self._stale_legs(today)
            for leg_id in ids:
                leg = self._Legs.pop(leg_id, None)
                if leg is None:
                    continue
                if leg.state == "WT":
                    try:
                        leg.stop  # noqa: B018
                    except LegError as exc:
                        self._log(f"Could not cancel waiting leg {leg_id}: {exc}", "error")
                if leg._uid:
                    self._dropped_uids.add(leg._uid)
            for leg_id in ids:
                if leg_id in self._triggers:
                    self._triggers.remove(leg_id)
            self._keep_leg_names()
        self._place_stops()
        self._in_on_new_day = True
        try:
            with self._leg_batch():
                self.onNewDay()
        except Exception:
            self._log(f"error in onNewDay\n{traceback.format_exc()}", "error")
        finally:
            self._in_on_new_day = False

    @property
    def turnoffTriggers(self):
        self._flush_legs()
        self.__inputTrigger = False
        self._triggers = []
        for leg in list(self._Legs.values()):
            if leg.state == "WT":
                leg.stop  # noqa: B018

    @property
    def symbolName(self):
        return self._data.symbolName

    @property
    def underlyingName(self):
        return self._data.underlyingName


__all__ = ["LegError", "LegUnavailable", "Strategy", "current_context", "indicator_requirements"]
