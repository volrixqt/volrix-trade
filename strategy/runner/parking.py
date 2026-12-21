from __future__ import annotations

from datetime import datetime, timedelta

PARK_GAP = timedelta(minutes=45)
WAKE_LEAD = timedelta(minutes=30)
PARK_QUIET = 300.0


class ParkingMixin:
    def next_session(self, at: datetime) -> datetime | None:
        starts = []
        for segment in {self.segment, *self.side_segments}:
            try:
                if self.calendar.is_open(segment, at):
                    return None
                following = self.calendar.next_open(segment, at)
            except KeyError:
                return None
            if following is None:
                return None
            starts.append(following)
        return min(starts) if starts else None

    def park_if_idle(self) -> bool:
        if self.stop_requested or self.done or self.delta or self.backfill_waiting or self.pending:
            return False
        if self.clock() - self.last_seen < PARK_QUIET:
            return False
        at = self.now_ist()
        following = self.next_session(at)
        if following is None or following - at < PARK_GAP:
            return False
        wake = following - WAKE_LEAD
        self.request_stop("Market closed")
        self.parked_until = wake
        self.parked_session = following
        self.events.log(
            f"Market closed until {following:%a %d %b %H:%M}: the process stops to save memory and "
            f"starts again at {wake:%a %d %b %H:%M}. Open legs stay with the leg handler."
        )
        return True

    def park(self) -> None:
        self.cancel_pending()
        self.save_variables()
        wake, following = self.parked_until, self.parked_session
        self.events.status(
            "waiting",
            f"Market closed; next session {following:%a %d %b %H:%M}. "
            f"Paused to save memory; starts again at {wake:%H:%M}.",
            resume_at=wake.isoformat(),
        )
