from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from core.marketdata.plan import StreamPlan
from core.marketdata.ticks import SEGMENT_EXCHANGE
from core.scheduling.market_calendar import ALL_WEEK

from . import schedule


class SessionsMixin:
    def scheduled(self, now: datetime) -> tuple[bool, datetime | None]:
        segments = [s for s in self.segments if s not in ALL_WEEK]
        if not segments:
            return False, None
        open_now, change, _ = schedule.state(self.calendar, segments, now)
        return open_now, change

    def window(self, now: datetime) -> tuple[bool, datetime | None]:
        if not self.segments:
            return False, None
        open_now, change = self.scheduled(now)
        return open_now or any(s in ALL_WEEK for s in self.segments), change

    def open_exchanges(self, now: datetime) -> frozenset[str] | None:
        if self.manual == "start":
            return None
        return frozenset(
            SEGMENT_EXCHANGE[segment]
            for segment in self.segments
            if segment not in ALL_WEEK
            and segment in SEGMENT_EXCHANGE
            and schedule.state(self.calendar, [segment], now)[0]
        )

    def active(self, plan: StreamPlan, opened: frozenset[str] | None) -> StreamPlan:
        if opened is None:
            return plan
        return replace(
            plan,
            instruments=[
                i
                for i in plan.instruments
                if i.segment in ALL_WEEK or SEGMENT_EXCHANGE.get(i.segment) in opened
            ],
        )
