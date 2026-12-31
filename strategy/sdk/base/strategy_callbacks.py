from __future__ import annotations

import traceback

from strategy.sdk.base.support import assignable

_LEG_RAISED = "error in running leg {leg_id}: {trace}"
_TRIGGER_RAISED = (
    "A queued trigger (re-entry, rollover or wait-trade leg) raised at {candle}, so the strategy stops "
    "for the rest of the day; open legs keep their stops and targets in the leg handler. The trigger "
    "stays queued for the next day.\n{trace}"
)
_CANDLE_CLOSE_RAISED = "error on running candle close..\n{trace}"
_PRICE_IGNORED = (
    "{action}(price={price}): a live order fills at the market, so the trade and the P&L use the real "
    "fill price, and the value returned is the latest traded price when the order goes out. Logged once."
)
_ORDER_IN_NEW_DAY = (
    "ORDER REFUSED at {day}: {action} cannot be called from onNewDay, which runs before the day's first "
    "candle. Place orders from minTrigger or onCandleClose."
)
_INTRADAY_CONTINUATION = (
    "continuePositional() is for positional strategies; an intraday strategy starts every day with init()."
)


def _legs_still_held(strategy):
    for leg_id in list(strategy._Legs):
        leg = strategy._Legs.get(leg_id)
        if leg is not None:
            yield leg_id, leg


def _fire_queued(strategy):
    fired = []
    for trigger in strategy._triggers:
        if isinstance(trigger, str):
            continue
        try:
            trigger()
        except Exception:
            trace = traceback.format_exc()
            strategy._log(_TRIGGER_RAISED.format(candle=strategy.currentCandle, trace=trace), "error")
            strategy._run = False
            break
        fired.append(trigger)
    return fired


class StrategyCallbacksMixin:
    def init(self):
        return None

    def computeIndicators(self):
        return None

    def onNewDay(self):
        return None

    def minTrigger(self):
        return None

    def onCandleClose(self):
        return None

    def onEnd(self):
        return None

    def runInit(self):
        with self._leg_batch():
            self.init()
            self.computeIndicators()

    def _run_min_trigger(self):
        with self._leg_batch():
            self.minTrigger()

    def runLeg(self, newday=False):
        with self._leg_batch():
            for leg_id, leg in _legs_still_held(self):
                try:
                    leg.runLeg(newday=newday)
                except Exception:
                    self._log(_LEG_RAISED.format(leg_id=leg_id, trace=traceback.format_exc()), "error")
            for trigger in _fire_queued(self):
                if trigger in self._triggers:
                    self._triggers.remove(trigger)

    def runOnCandleClose(self):
        try:
            with self._leg_batch():
                self.onCandleClose()
        except Exception:
            self._log(_CANDLE_CLOSE_RAISED.format(trace=traceback.format_exc()), "error")

    def runEnd(self):
        closed = self.intradayTrades
        self.trades.extend(closed)
        self.intradayTrades = []
        with self._leg_batch():
            self.onEnd()

    @property
    def finish(self):
        self._run = False

    def stop_backtest(self):
        return self.finish

    def _reject_order_in_new_day(self, action):
        refused = bool(self.__dict__.get("_in_on_new_day"))
        if refused:
            self._log(_ORDER_IN_NEW_DAY.format(day=self.currentDay, action=action), "warning")
        return refused

    def _note_price(self, action, price):
        if price is not None and not self.__dict__.get("_price_noted"):
            self._price_noted = True
            self._log(_PRICE_IGNORED.format(action=action, price=price), "warning")

    def continuePositional(self, enabled=True):
        if not (enabled and self.intraday):
            self._continueVars = bool(enabled)
            return self._continueVars
        if not self.__dict__.get("_continueRefused"):
            self._continueRefused = True
            self._log(_INTRADAY_CONTINUATION, "warning")
        return False

    @assignable
    def continuedFrom(self):
        return self.__dict__.get("_continuedFrom")
