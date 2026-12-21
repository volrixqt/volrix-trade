from __future__ import annotations

import traceback
from datetime import datetime

from strategy.runner.times import MINUTE


class ClosingMixin:
    def protect(self) -> None:
        strategy = self.strategy
        self.protected_day = self.day
        self.guarded("stop_reentry_all", strategy.stop_reentry_all)
        self.guarded("turnoffTriggers", lambda: strategy.turnoffTriggers)

    def close_delta_day(self, candle: datetime) -> None:
        strategy = self.strategy
        if not strategy.intraday or self.squared_off_day == self.day:
            return
        day_over = self.last_session_minute(candle)
        if not (day_over or (not strategy._run and strategy.position)):
            return
        if self.guarded("Intraday square-off", strategy.squareoff_all, remark="Delta intraday day-end"):
            self.squared_off_day = self.day
            moment = "the day's last minute" if day_over else "finish()"
            self.events.log(
                f"Delta intraday square-off after {moment} ({candle:%H:%M}): squared off every leg."
            )

    def close_intraday(self, candle: datetime) -> None:
        strategy = self.strategy
        if not strategy.intraday or self.delta:
            return
        try:
            cutoff = self.data.intraday_cutoff(candle.date())
        except Exception:
            self.events.log(f"Couldn't work out the intraday cutoff:\n{traceback.format_exc()}", "error")
            return
        if cutoff is None:
            return
        if candle + MINUTE < cutoff:
            if not strategy._run and strategy.position and self.protected_day != self.day:
                self.protect()
            return
        if self.squared_off_day != self.day:
            self.protect()
            if self.guarded(
                "Intraday square-off",
                strategy.squareoff_all,
                turnOffTriggers=True,
                remark="Intraday session square-off",
            ):
                self.squared_off_day = self.day
                self.events.log(f"Intraday cutoff {cutoff:%H:%M}: squared off every leg.")
        strategy._run = False
        self.cutoff_day = self.day
