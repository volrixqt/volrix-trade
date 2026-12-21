from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from core.strategies.controls import Controls, controls_key, unpack

ONCE_GRACE = timedelta(seconds=90)
ONCE_KEY = "strategy:once:{run_id}"
ONCE_KEEP_SECONDS = 7 * 86400


class ControlsMixin:
    def read_controls(self, reads: dict[str, Any] | None = None) -> Controls | None:
        if self.redis is None:
            return None
        try:
            raw = reads["controls"] if reads is not None else self.redis.hgetall(controls_key(self.strategy_id))
            return unpack(raw)
        except Exception:
            return None

    def refresh_controls(self, reads: dict[str, Any] | None = None) -> None:
        controls = self.read_controls(reads)
        if controls is None:
            return
        self.apply_autorun(controls.autorun)
        strategy = self.strategy
        execution = strategy._run_payload.setdefault("execution", {})
        wanted = [{**account, "enabled": True} for account in controls.accounts]
        current = [
            {
                **{k: v for k, v in account.items() if k in ("account_id", "multiplier", "leverage")},
                "enabled": True,
            }
            for account in execution.get("accounts") or []
            if account.get("enabled", True)
        ]
        if wanted and wanted != current:
            execution["accounts"] = wanted
            shown = ", ".join(f"account {a['account_id']} ×{a['multiplier']}" for a in wanted)
            self.events.log(f"New entries now go to {shown}.")
        if controls.mode and controls.mode != execution.get("mode"):
            execution["mode"] = controls.mode
        if bool(getattr(strategy, "_entries_paused", False)) != controls.paused:
            strategy._entries_paused = controls.paused
            self.events.log(
                "New entries are paused; open legs keep their stops, targets and exits."
                if controls.paused
                else "New entries are allowed again."
            )

    def apply_autorun(self, autorun: bool) -> None:
        if autorun == self.autorun:
            return
        self.autorun = autorun
        if autorun:
            self.keep_once_day(None)
            self.events.log(
                "Autorun is on: the strategy runs every trading day of its schedule until stopped."
            )
            return
        if self.day_ok and self.day is not None and not self.session_over(self.day):
            self.keep_once_day(self.day)
            self.events.log(f"Autorun is off: the strategy stops after the session of {self.day:%a %d %b}.")
        else:
            self.keep_once_day(None)
            self.events.log("Autorun is off: the strategy runs its next session, then stops.")

    def keep_once_day(self, day: date | None) -> None:
        self.once_day = day
        if self.redis is None:
            return
        key = ONCE_KEY.format(run_id=self.run_id)
        try:
            if day is None:
                self.redis.delete(key)
            else:
                self.redis.set(key, day.isoformat(), ex=ONCE_KEEP_SECONDS)
        except Exception:
            pass

    def restore_once_day(self) -> None:
        if self.autorun or self.redis is None:
            return
        try:
            raw = self.redis.get(ONCE_KEY.format(run_id=self.run_id))
            day = date.fromisoformat(raw.decode() if isinstance(raw, bytes) else str(raw)) if raw else None
        except Exception:
            return
        if day is not None:
            self.once_day = day
            self.events.log(f"Autorun is off: this run already began the session of {day:%a %d %b %Y}.")

    def finish_once(self) -> None:
        day = self.once_day
        if self.autorun or day is None or self.stop_requested or not self.session_over(day, ONCE_GRACE):
            return
        self.events.log(
            f"The session of {day:%a %d %b %Y} is over and autorun is off, so the strategy stops. "
            "Open legs stay with the leg handler. Start it again to run another session."
        )
        self.done = True
        self.request_stop(f"Ran the session of {day:%a %d %b}; autorun is off, so it stopped.")
