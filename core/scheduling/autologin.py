from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .market_calendar import BSE_EQ, BSE_FO, NSE_EQ, NSE_FO, SEARCH_DAYS, TRADED_SEGMENTS, Calendar

IST = ZoneInfo("Asia/Kolkata")

DEFAULT_TIME = time(8, 30)
EARLIEST = time(7, 30)
LATEST = time(9, 0)
STEP_MINUTES = 5
CATCH_UP_UNTIL = time(15, 45)
CATCH_UP_SEGMENTS = (NSE_EQ, NSE_FO, BSE_EQ, BSE_FO)


class InvalidLoginTime(ValueError):
    pass


def parse_login_time(value: str | time | None) -> time:
    if value is None or value == "":
        return DEFAULT_TIME
    if isinstance(value, time):
        parsed = value.replace(second=0, microsecond=0, tzinfo=None)
    else:
        text = str(value).strip()
        try:
            hours, minutes = text.split(":")[:2]
            parsed = time(int(hours), int(minutes))
        except ValueError:
            raise InvalidLoginTime("Enter a time like 08:30.") from None
    if parsed < EARLIEST or parsed > LATEST:
        raise InvalidLoginTime("Choose a time between 07:30 and 09:00 IST.")
    if parsed.minute % STEP_MINUTES:
        raise InvalidLoginTime("Use a time in 5-minute steps, like 08:30 or 08:35.")
    return parsed


def format_time(value: time) -> str:
    return value.strftime("%H:%M")


def ist_date(moment: datetime) -> date:
    return moment.astimezone(IST).date()


@dataclass(frozen=True)
class LoginSchedule:
    account_id: int
    at: time = DEFAULT_TIME
    label: str = ""
    broker: str = ""
    logged_in_today: bool = False
    last_run: date | None = None
    segments: tuple[str, ...] = TRADED_SEGMENTS

    def runs_on(self, day: date, calendar: Calendar) -> bool:
        return calendar.trades_on(self.segments, day)

    def run_at(self, day: date) -> datetime:
        return datetime.combine(day, self.at, IST)

    def next_run(self, after: datetime, calendar: Calendar) -> datetime | None:
        local = after.astimezone(IST)
        days = calendar.iter_trading_days(
            self.segments, local.date(), local.date() + timedelta(days=SEARCH_DAYS)
        )
        return next((self.run_at(d.date) for d in days if self.run_at(d.date) > local), None)

    def next_pending(self, now: datetime, calendar: Calendar) -> datetime | None:
        today = ist_date(now)
        upcoming = self.next_run(now, calendar)
        if upcoming is not None and self.last_run == today and ist_date(upcoming) == today:
            return self.next_run(self.run_at(today), calendar)
        return upcoming

    def catch_up_until(self, day: date, calendar: Calendar) -> time:
        ends = [
            session.end
            for segment in self.segments
            if segment in CATCH_UP_SEGMENTS and segment in calendar.hours
            for session in calendar.day(segment, day).sessions
        ]
        return max(ends, default=CATCH_UP_UNTIL)

    def needs_catch_up(self, now: datetime, calendar: Calendar, until: time | None = None) -> bool:
        local = now.astimezone(IST)
        today = local.date()
        return (
            self.run_at(today) <= local
            and local.time() < (until or self.catch_up_until(today, calendar))
            and not self.logged_in_today
            and self.last_run != today
            and self.runs_on(today, calendar)
        )

    def same_timing(self, other: LoginSchedule) -> bool:
        return self.at == other.at and self.segments == other.segments

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id,
            "label": self.label,
            "broker": self.broker,
            "time": format_time(self.at),
            "logged_in_today": self.logged_in_today,
            "last_run": self.last_run.isoformat() if self.last_run else None,
            "segments": list(self.segments),
        }

    @classmethod
    def from_dict(cls, data: dict) -> LoginSchedule:
        try:
            at = parse_login_time(data.get("time"))
        except InvalidLoginTime:
            at = DEFAULT_TIME
        last_run = data.get("last_run")
        return cls(
            account_id=int(data["account_id"]),
            at=at,
            label=str(data.get("label") or ""),
            broker=str(data.get("broker") or ""),
            logged_in_today=bool(data.get("logged_in_today")),
            last_run=date.fromisoformat(last_run) if last_run else None,
            segments=tuple(str(s) for s in data.get("segments") or TRADED_SEGMENTS),
        )
