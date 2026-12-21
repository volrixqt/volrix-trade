from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime, time

from core.scheduling.autologin import LoginSchedule, ist_date
from core.scheduling.market_calendar import Calendar, hhmm

from .registry import IST, parse_time


def catch_up_until(env: dict[str, str] | None = None) -> time | None:
    env = os.environ if env is None else env
    return parse_time(env.get("AUTO_LOGIN_CATCH_UP_UNTIL", ""), None)


@dataclass
class LoginRun:
    schedule: LoginSchedule
    at: datetime
    reason: str

    @property
    def day(self) -> date:
        return ist_date(self.at)

    def message(self) -> tuple[dict, str]:
        local = self.at.astimezone(IST)
        payload = {
            "job": "accounts.auto_login",
            "account_id": self.schedule.account_id,
            "date": local.date().isoformat(),
            "reason": self.reason,
            "scheduled_for": local.isoformat(timespec="minutes"),
        }
        return payload, f"accounts.auto_login:{self.schedule.account_id}:{local.date().isoformat()}"


@dataclass
class LoginPlan:
    until: time | None = None
    schedules: dict[int, LoginSchedule] = field(default_factory=dict)
    next_at: dict[int, datetime] = field(default_factory=dict)
    published: set[tuple[int, date]] = field(default_factory=set)
    sending: set[tuple[int, date]] = field(default_factory=set)
    retry: dict[tuple[int, date], LoginRun] = field(default_factory=dict)
    loaded: bool = False
    calendar: Calendar = field(default_factory=Calendar)
    calendar_ready: bool = True
    caught_up: bool = False

    def _plan(self, account_id: int, after: datetime) -> None:
        upcoming = self.schedules[account_id].next_run(after, self.calendar)
        if upcoming is None:
            self.next_at.pop(account_id, None)
        else:
            self.next_at[account_id] = upcoming

    def _taken(self, key: tuple[int, date]) -> bool:
        return key in self.published or key in self.sending or key in self.retry

    def set_calendar(self, calendar: Calendar, now: datetime) -> list[LoginRun]:
        self.calendar = calendar
        self.calendar_ready = True
        for account_id in self.schedules:
            pending = self.next_at.get(account_id)
            if pending is None or pending > now:
                self._plan(account_id, now)
        return self.catch_up(now)

    def load(self, schedules: list[LoginSchedule], now: datetime) -> list[LoginRun]:
        self.loaded = True
        old_schedules, old_next = self.schedules, self.next_at
        self.schedules = {schedule.account_id: schedule for schedule in schedules}
        self.next_at = {}
        for account_id, schedule in self.schedules.items():
            old = old_schedules.get(account_id)
            if old is not None and old.same_timing(schedule) and account_id in old_next:
                self.next_at[account_id] = old_next[account_id]
            else:
                self._plan(account_id, now)
        today = ist_date(now)
        self.published = {key for key in self.published if key[1] >= today}
        self.sending = {key for key in self.sending if key[1] >= today}
        self.retry = {key: run for key, run in self.retry.items() if key[1] >= today}
        return self.catch_up(now)

    def catch_up(self, now: datetime) -> list[LoginRun]:
        if self.caught_up or not self.loaded or not self.calendar_ready:
            return []
        self.caught_up = True
        today = ist_date(now)
        runs = []
        for schedule in self.schedules.values():
            key = (schedule.account_id, today)
            if schedule.needs_catch_up(now, self.calendar, self.until) and not self._taken(key):
                self.sending.add(key)
                runs.append(LoginRun(schedule, now, "startup"))
        return runs

    def sent(self, run: LoginRun) -> None:
        key = (run.schedule.account_id, run.day)
        self.sending.discard(key)
        self.retry.pop(key, None)
        self.published.add(key)

    def failed(self, run: LoginRun) -> None:
        key = (run.schedule.account_id, run.day)
        self.sending.discard(key)
        if key not in self.published:
            self.retry[key] = run

    def _retries(self, now: datetime) -> list[LoginRun]:
        runs = []
        local = now.astimezone(IST)
        for key, run in list(self.retry.items()):
            del self.retry[key]
            account_id, day = key
            schedule = self.schedules.get(account_id)
            if (
                schedule is None
                or day != local.date()
                or key in self.published
                or schedule.last_run == day
                or not schedule.runs_on(day, self.calendar)
            ):
                continue
            until = self.until or schedule.catch_up_until(day, self.calendar)
            if local.time() >= until:
                continue
            self.sending.add(key)
            runs.append(run)
        return runs

    def due(self, now: datetime) -> list[LoginRun]:
        runs = self._retries(now)
        local = now.astimezone(IST)
        for account_id, at in list(self.next_at.items()):
            if at > now:
                continue
            schedule = self.schedules[account_id]
            self._plan(account_id, max(at, now))
            day = ist_date(at)
            until = self.until or schedule.catch_up_until(day, self.calendar)
            if day != local.date() or local.time() >= until:
                continue
            if self._taken((account_id, day)) or schedule.last_run == day:
                continue
            if not schedule.runs_on(day, self.calendar):
                continue
            self.sending.add((account_id, day))
            runs.append(LoginRun(schedule, at, "schedule"))
        return runs

    def seconds_until_next(self, now: datetime) -> float | None:
        if not self.next_at:
            return None
        return max(0.0, (min(self.next_at.values()) - now).total_seconds())

    def describe(self, now: datetime) -> list[str]:
        lines = []
        for account_id, schedule in sorted(self.schedules.items()):
            upcoming = self.next_at.get(account_id)
            lines.append(
                f"auto-login #{account_id} {schedule.label} ({schedule.broker}): "
                f"{schedule.at.strftime('%H:%M')} IST on trading days, next at "
                + (upcoming.isoformat(timespec="minutes") if upcoming else "none (no trading day ahead)")
                + (", logged in today" if schedule.logged_in_today else "")
            )
        return lines

    def status(self) -> list[dict]:
        out = []
        for account_id, schedule in sorted(self.schedules.items()):
            upcoming = self.next_at.get(account_id)
            out.append(
                {
                    "account_id": account_id,
                    "label": schedule.label,
                    "time": hhmm(schedule.at),
                    "next_at": upcoming.isoformat(timespec="minutes") if upcoming else None,
                }
            )
        return out
