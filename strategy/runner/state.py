from __future__ import annotations

import traceback

from strategy.database.variables import restore_values, should_restore


class StateMixin:
    def restore_variables(self) -> None:
        strategy = self.strategy
        strategy._continuedFrom = None
        if self.params.get("fresh"):
            self.guarded("Clearing saved variables", self.variables.clear)
            return
        try:
            saved = self.variables.load()
        except Exception:
            self.events.log(f"Couldn't read the saved variables:\n{traceback.format_exc()}", "warning")
            return
        if saved is None:
            return
        foreign = self.variables.foreign(saved)
        if foreign:
            self.events.log(
                f"The variables saved under strategy id {self.strategy_id} weren't restored: {foreign}.",
                "warning",
            )
            self.guarded("Clearing saved variables", self.variables.clear)
            return
        today = self.now_ist().date()
        intraday = bool(strategy.intraday)
        if not should_restore(saved, today, intraday, self.carries_over(today)):
            if saved.values:
                self.events.log(
                    f"Saved variables from {saved.day} weren't restored (a new day for this strategy)."
                )
            return
        legs = dict(strategy.__dict__.get("_Legs") or {})
        restore_values(strategy, saved.values, saved.carried, legs)
        if not intraday:
            strategy._continueVars = saved.continue_vars
        if saved.day is not None:
            self.restored = (saved.day, saved.values, saved.carried)
            self.last_day = saved.day
        if saved.values:
            names = ", ".join(sorted(saved.values))
            self.events.log(f"Restored {len(saved.values)} variable(s) saved on {saved.day}: {names}.")
        if saved.day == today:
            strategy._continuedFrom = saved.continued_from
            return
        strategy._continuedFrom = saved.day
        self.events.log(f"Continuing the positional state saved on {saved.day}.")

    def save_variables(self) -> None:
        day = self.day or self.last_day
        if day is None:
            return
        try:
            failed = self.variables.save(self.strategy, day)
        except Exception:
            self.events.log(f"Couldn't save the strategy's variables:\n{traceback.format_exc()}", "warning")
            return
        if failed:
            self.events.log(
                f"These variables can't be saved, so a restart loses them: {', '.join(sorted(failed))}.",
                "warning",
            )
