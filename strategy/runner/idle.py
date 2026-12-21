from __future__ import annotations

from strategy.runner.calendar import fetch_calendar

IDLE_CHECK = 10.0

NO_DATA_WARNING = 180.0


class IdleMixin:
    def idle(self) -> None:
        now = self.monotonic()
        if now < self.next_idle_check:
            return
        self.next_idle_check = now + IDLE_CHECK
        self.refresh_idle_state()
        controls = self.read_controls()
        if controls is not None:
            self.apply_autorun(controls.autorun)
        self.finish_once()
        if not self.stop_requested and not self.park_if_idle():
            self.prepare_next_day()

    def refresh_idle_state(self) -> None:
        at = self.now_ist()
        try:
            open_now = self.calendar.is_open(self.segment, at)
        except KeyError:
            open_now = False
        state = self.events.state
        if open_now:
            quiet = self.clock() - self.last_seen
            if quiet > NO_DATA_WARNING and not self.no_data_warned and state == "running":
                self.no_data_warned = True
                self.events.log(f"No market data for {int(quiet // 60)} minutes.", "warning")
            if state in (None, "starting"):
                self.set_state("running")
            return
        if self.backfill_waiting:
            self.backfill_given_up()
            state = None
        if state in (None, "starting", "running"):
            try:
                following = self.calendar.next_open(self.segment, at)
            except KeyError:
                following = None
            message = (
                f"Market closed; next session {following:%a %d %b %H:%M}" if following else "Market closed"
            )
            self.set_state("waiting", message)

    def reload_calendar(self) -> None:
        calendar = fetch_calendar(self.transport, attempts=1)
        if calendar is None:
            self.events.log("Couldn't reload the market calendar; keeping the one loaded.", "warning")
            return
        self.calendar = calendar
        setter = getattr(self.data, "set_calendar", None)
        if callable(setter):
            self.guarded("Updating the calendar", setter, calendar)
        else:
            self.data.calendar = calendar
        self.events.log("Market calendar reloaded.")
