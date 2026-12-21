from __future__ import annotations

import gc
import queue
import traceback

from core.messaging.messaging import CALENDAR_UPDATED, MD_MINUTE_EXCHANGE
from strategy.runner.constants import SQUAREOFF_REMARK
from strategy.runner.errors import StartFailed
from strategy.runner.minutes import cancel_sync


class LifecycleMixin:
    def prepare(self) -> None:
        if self.params.get("fresh"):
            reply = self.call_legs_at_start("archive", strategy_id=self.strategy_id)
            self.events.log(f"Fresh start: archived {reply.get('count', 0)} earlier leg(s).")
        reply = self.call_legs_at_start("sync", strategy_id=self.strategy_id)
        self.start_clock()
        snapshots = reply.get("legs") or []
        try:
            self.strategy._sync_legs(snapshots)
        except Exception as exc:
            raise StartFailed(
                f"Adopting the strategy's legs failed: {type(exc).__name__}: {exc}", traceback.format_exc()
            ) from None
        if snapshots:
            self.events.log(f"Adopted {len(snapshots)} leg(s) from the leg handler.")
        if reply.get("foreign"):
            self.events.log(
                f"Left {reply['foreign']} leg(s) of an earlier strategy that had id {self.strategy_id} "
                "with the leg handler: they aren't this strategy's.",
                "warning",
            )
        try:
            self.strategy.runInit()
        except Exception as exc:
            raise StartFailed(f"init() raised {type(exc).__name__}: {exc}", traceback.format_exc()) from None
        self.init_ran_at_start = True
        self.restore_variables()
        self.restore_once_day()
        self.refresh_controls()
        for exchange in self.side_exchanges:
            self.transport.subscribe(MD_MINUTE_EXCHANGE.format(exchange=exchange), self.on_side_minute)
        self.transport.subscribe(MD_MINUTE_EXCHANGE.format(exchange=self.exchange), self.on_minute_message)
        self.transport.subscribe(CALENDAR_UPDATED, self.on_calendar_message)
        gc.collect()
        gc.freeze()
        self.start_day_now()
        self.last_seen = self.clock()
        self.refresh_idle_state()

    def cancel_pending(self) -> None:
        for work in self.pending.values():
            cancel_sync(work)
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            if kind == "minute":
                cancel_sync(payload)

    def shutdown(self) -> None:
        squareoff = self.squareoff is not None and self.squareoff.is_set()
        if self.parked_until is not None and not squareoff:
            self.park()
            return
        self.parked_until = None
        self.set_state("stopping", "Stopping and squaring off" if squareoff else "Stopping")
        self.cancel_pending()
        if squareoff:
            if self.guarded("Square-off", self.strategy.squareoff_all, remark=SQUAREOFF_REMARK):
                self.events.log("Squared off every leg (stopped by the user).")
            else:
                self.squareoff_rest()
            if getattr(self.strategy, "_continueVars", False):
                self.strategy._continueVars = False
                self.events.log(
                    "The square-off ends the positional continuation; the next day starts with init()."
                )
        if squareoff or self.done:
            self.guarded("onEnd()", self.strategy.runEnd)
        elif self.strategy_defines("onEnd"):
            self.events.log(
                "onEnd() didn't run: the run isn't over (a stop without square-off, a restart or a redeploy). "
                "It runs when the run ends: a stop with square-off, after the square-off, or the end of a "
                "run with autorun off."
            )
        self.save_variables()
        if self.done:
            self.events.status("stopped", self.stop_reason, done=True)
        else:
            self.set_state("stopped", self.stop_reason)

    def strategy_defines(self, name: str) -> bool:
        base = getattr(self.sdk, "Strategy", None)
        own = getattr(type(self.strategy), name, None)
        return own is not None and (base is None or own is not getattr(base, name, None))
