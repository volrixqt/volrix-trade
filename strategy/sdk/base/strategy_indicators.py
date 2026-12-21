from __future__ import annotations

import datetime
from contextlib import contextmanager

from strategy.sdk.base.cache import CM
from strategy.sdk.base.strategy_common import current_context, indicator_requirements
from strategy.sdk.base.support import (
    ANALYTIC_INDICATOR_LENGTHS,
    VOLUME_INDICATOR_LENGTHS,
    session_start,
    validate_length,
)

_DELTA_OPENING = datetime.time(9, 15)
_LEVEL_INDICATORS = ("pivotpoints", "cpr")


def _has_fixed_length(indicator):
    return indicator in VOLUME_INDICATOR_LENGTHS or indicator in ANALYTIC_INDICATOR_LENGTHS


def _base_length(indicator, inputs):
    fallback = VOLUME_INDICATOR_LENGTHS.get(indicator, ANALYTIC_INDICATOR_LENGTHS.get(indicator, 1))
    length = inputs.get("length", fallback)
    if _has_fixed_length(indicator):
        length = validate_length(length)
    return 30 if isinstance(length, dict) else length


def _padded(factor):
    def history(strategy, length, inputs):
        return length * factor + 20

    return history


def _macd_history(strategy, length, inputs):
    return max(inputs.get(key, 0) for key in ("fast", "slow", "signal")) * 2


def _keltner_history(strategy, length, inputs):
    atr_length = inputs.get("atr_length")
    widest = max(length, length if atr_length is None else atr_length)
    return widest * 2 + 20


def _session_opening(strategy):
    kind = strategy._kind
    day = strategy.currentDay
    if kind == "mcx" and callable(getattr(strategy._data, "get_day_start_datetime", None)):
        return strategy._data.get_day_start_datetime(day)
    clock = _DELTA_OPENING if kind == "delta" else session_start(day, kind)
    return datetime.datetime.combine(day, clock)


def _orb_history(strategy, length, inputs):
    elapsed = int((strategy.currentCandle - _session_opening(strategy)).total_seconds() / 60)
    step = strategy.timeframe
    if not isinstance(step, int):
        step = 1
    return max(50, int(elapsed / step) + 10)


_HISTORY_RULES = {
    "macd": _macd_history,
    "supertrend": _padded(3),
    "keltner": _keltner_history,
    "orb": _orb_history,
}
_DEFAULT_HISTORY = _padded(2)


def _raises_on_mcx(indicator, inputs):
    if _has_fixed_length(indicator):
        return True
    return indicator in _LEVEL_INDICATORS and inputs.get("daily_df") is not None


class StrategyIndicatorsMixin:
    def reset_cm(self):
        CM.reset_day()
        self._data.dailyCacheReset()

    def reset_cm_min(self):
        CM.reset_min()

    @contextmanager
    def as_indicator(self, requirements):
        tokens = [
            (variable, variable.set(value))
            for variable, value in ((current_context, "indicator"), (indicator_requirements, requirements))
        ]
        try:
            yield
        finally:
            for variable, token in tokens:
                variable.reset(token)

    def _indicator_requirements(self, indicatorName, kwargs):
        length = _base_length(indicatorName, kwargs)
        rule = _HISTORY_RULES.get(indicatorName, _DEFAULT_HISTORY)
        return {
            "length": rule(self, length, kwargs),
            "indicator": indicatorName,
            "prevDays": kwargs.get("prevDays"),
        }

    def register_indicator(self, indicator_name=None, name=None, idx=None, **inputs):
        explicit = {} if idx is None else {"idx": idx}
        return self.applyIndicator(indicatorName=indicator_name, name=name, **inputs, **explicit)

    @CM.cache
    def applyIndicator(self, indicatorName=None, name=None, idx=None, **kwargs):
        if name in self.attrNames:
            with self.as_indicator(self._indicator_requirements(indicatorName, kwargs)):
                lenient = self._kind == "mcx"
                try:
                    return self.INDICATORS.indicatorsName[indicatorName](**kwargs)
                except ValueError:
                    if not lenient or _raises_on_mcx(indicatorName, kwargs):
                        raise
                    return None

        def rerun():
            return self.applyIndicator(indicatorName=indicatorName, name=name, idx=idx, **kwargs)

        self.attrNames[name] = rerun
        return None
