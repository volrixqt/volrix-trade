from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import HTTPException, Query, Request, status

from core.scheduling.autologin import LoginSchedule
from core.scheduling.market_calendar import (
    CLOSE,
    IST,
    SEGMENT_NAMES,
    SEGMENTS,
    SHOWN_SEGMENTS,
    Calendar,
    Day,
    Session,
    TradingDay,
    hhmm,
    ist_today,
    mcx_close,
)

from ...database import calendar as queries
from ...database.calendar_store import load_calendar, load_hours, override_from_row, parse_moment, sync_status
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import MarketOverride
from ...schemas.calendar import (
    AutoLoginDay,
    AutoLoginPlan,
    AutoLoginPlanItem,
    CalendarDay,
    CalendarOut,
    ClosedDayOut,
    DayOut,
    DefaultHoursOut,
    OverrideOut,
    SegmentNow,
    SegmentOut,
    SessionOut,
    SyncOut,
    TradingDayOut,
    TradingDaysOut,
)
from ..accounts.accounts_schedule import login_schedule
from .sync import CalendarSync

MAX_DAYS = 120
DEFAULT_SPAN = 30
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def session_out(session: Session) -> SessionOut:
    return SessionOut(name=session.name, start=hhmm(session.start), end=hhmm(session.end))


def override_out(row: MarketOverride) -> OverrideOut:
    item = override_from_row(row)
    return OverrideOut(
        id=item.id,
        date=item.day,
        segments=list(item.segments),
        action=item.action,
        sessions=[session_out(s) for s in item.sessions],
        reason=item.reason,
        created_by=item.created_by,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def day_out(day: Day) -> DayOut:
    return DayOut(
        segment=day.segment,
        date=day.date,
        open=day.open,
        sessions=[session_out(s) for s in day.sessions],
        pre_open=session_out(day.pre_open) if day.pre_open else None,
        source=day.source,
        titles=list(day.titles),
        notes=list(day.notes),
        specials=list(day.specials),
        override_id=day.override.id if day.override else None,
    )


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def sync_out(saved: dict[str, Any], running: bool) -> SyncOut:
    return SyncOut(
        running=running,
        last_success_at=parse_moment(saved.get("last_success_at")),
        last_attempt_at=parse_moment(saved.get("last_attempt_at")),
        last_error=saved.get("last_error") or None,
        window_start=_date(saved.get("window_start")),
        window_end=_date(saved.get("window_end")),
        events=_int(saved.get("events")),
        mapped=_int(saved.get("mapped")),
    )


def calendar_sync(request: Request) -> CalendarSync:
    return request.app.state.calendar_sync


def now_out(calendar: Calendar, segment: str, now: datetime) -> SegmentNow:
    local = now.astimezone(IST)
    session = calendar.day(segment, local.date()).session_at(local.time())
    return SegmentNow(
        segment=segment,
        open=session is not None,
        session=session_out(session) if session else None,
        closes_at=calendar.next_close(segment, now),
        next_open=None if session else calendar.next_open(segment, now),
    )


async def _auto_login_accounts(db) -> list[LoginSchedule]:
    accounts = await queries.auto_login_accounts(db)
    return [login_schedule(account) for account in accounts]


def auto_login_day(calendar: Calendar, schedules: list[LoginSchedule], day: date) -> AutoLoginDay | None:
    if not schedules:
        return None
    runs = [s for s in schedules if s.runs_on(day, calendar)]
    skipped = sum(
        1 for s in schedules if s not in runs and calendar.market_closed(s.segments, day) is not None
    )
    return AutoLoginDay(logins=len(runs), skipped=skipped)


async def read_calendar(
    request: Request,
    db: Db,
    start: date | None = None,
    days: int = Query(30, ge=1, le=MAX_DAYS),
) -> CalendarOut:
    now = utcnow()
    today = ist_today(now)
    first = start or today
    calendar = await load_calendar(
        db, min(first, today) - timedelta(days=1), first + timedelta(days=days + 400)
    )
    overrides = await queries.overrides_since(db, min(first, today))
    schedules = await _auto_login_accounts(db)
    saved = await sync_status(db)
    await db.commit()
    rows = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        rows.append(
            CalendarDay(
                date=day,
                weekday=WEEKDAY_NAMES[day.weekday()],
                today=day == today,
                segments={segment: day_out(calendar.day(segment, day)) for segment in SHOWN_SEGMENTS},
                auto_login=auto_login_day(calendar, schedules, day),
            )
        )
    return CalendarOut(
        today=today,
        start=first,
        segments=[SegmentOut(key=s, name=SEGMENT_NAMES[s]) for s in SHOWN_SEGMENTS],
        days=rows,
        now=[now_out(calendar, segment, now) for segment in SHOWN_SEGMENTS],
        overrides=[override_out(row) for row in overrides],
        sync=sync_out(saved, calendar_sync(request).running),
        mcx_close_today=hhmm(mcx_close(today)),
    )


async def read_day(segment: str, day: date, db: Db) -> DayOut:
    if segment not in SEGMENTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown segment {segment}.")
    calendar = await load_calendar(db, day - timedelta(days=1), day + timedelta(days=1))
    await db.commit()
    return day_out(calendar.day(segment, day))


async def run_sync(request: Request, db: Db) -> SyncOut:
    sync = calendar_sync(request)
    if sync.running:
        raise HTTPException(status.HTTP_409_CONFLICT, "A calendar sync is already running.")
    await db.commit()
    await sync.run(reason="manual")
    return sync_out(await sync_status(db), sync.running)


async def auto_login_plan(db: Db, day: Annotated[date | None, Query(alias="date")] = None) -> AutoLoginPlan:
    target = day or ist_today()
    calendar = await load_calendar(db, target - timedelta(days=1), target + timedelta(days=1))
    schedules = await _auto_login_accounts(db)
    await db.commit()
    items = []
    for schedule in sorted(schedules, key=lambda s: s.account_id):
        runs = schedule.runs_on(target, calendar)
        open_segments = [s for s in schedule.segments if calendar.day(s, target).open]
        closed = [s for s in schedule.segments if s not in open_segments]
        if runs:
            action = "login"
            reason = f"Logs in: {', '.join(SEGMENT_NAMES[s] for s in open_segments)} open."
        elif (titles := calendar.market_closed(schedule.segments, target)) is not None:
            action, reason = "skip", f"No login: market closed ({', '.join(titles)})."
        else:
            action, reason = (
                "no_run",
                "No login: not a trading day (weekend). Add a trading day to trade on it.",
            )
        items.append(
            AutoLoginPlanItem(
                account_id=schedule.account_id,
                label=schedule.label,
                broker=schedule.broker,
                time=hhmm(schedule.at),
                runs_today=runs,
                action=action,
                reason=reason,
                open_segments=open_segments,
                closed_segments=closed,
            )
        )
    return AutoLoginPlan(date=target, accounts=items)


def trading_day_out(item: TradingDay, changed: bool = False) -> TradingDayOut:
    entries = [d.override for d in item.days if d.override is not None and d.override.action != CLOSE]
    return TradingDayOut(
        changed=changed or bool(entries),
        date=item.date,
        weekday=WEEKDAY_NAMES[item.date.weekday()],
        source=item.source,
        segments={d.segment: day_out(d) for d in item.days},
        entry=bool(entries),
        reason=entries[0].reason if entries else None,
    )


def closed_day_out(calendar: Calendar, segments: list[str], day: date) -> ClosedDayOut:
    resolved = [calendar.day(s, day) for s in segments]
    return ClosedDayOut(
        changed=any(d.override is not None for d in resolved),
        date=day,
        weekday=WEEKDAY_NAMES[day.weekday()],
        reason=", ".join(calendar.closed_titles(segments, day)) or "Closed",
        specials=list(dict.fromkeys(title for d in resolved for title in d.specials)),
    )


def _segments_query(segment: list[str] | None) -> list[str]:
    wanted = [s.strip().upper() for s in segment or () if s.strip()]
    unknown = [s for s in wanted if s not in SEGMENTS]
    if unknown:
        raise FieldErrors({"segment": f"Unknown segment {', '.join(unknown)}."})
    return [s for s in SEGMENTS if s in wanted] or list(SHOWN_SEGMENTS)


async def list_trading_days(
    db: Db,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    segment: Annotated[list[str] | None, Query()] = None,
) -> TradingDaysOut:
    segments = _segments_query(segment)
    first = start or ist_today()
    last = end or first + timedelta(days=DEFAULT_SPAN - 1)
    if last < first:
        raise FieldErrors({"to": "Pick a date on or after the start."})
    if (last - first).days >= MAX_DAYS:
        raise FieldErrors({"to": f"Ask for at most {MAX_DAYS} days."})
    calendar = await load_calendar(db, first - timedelta(days=1), last + timedelta(days=1))
    await db.commit()
    days = calendar.trading_days(segments, first, last)
    trading = {item.date for item in days}
    changed = {o.day for o in calendar.overrides if any(s in segments for s in o.segments)}
    closed = [
        closed_day_out(calendar, segments, first + timedelta(days=offset))
        for offset in range((last - first).days + 1)
        if first + timedelta(days=offset) not in trading
    ]
    return TradingDaysOut(
        start=first,
        end=last,
        segments=segments,
        days=[trading_day_out(item, item.date in changed) for item in days],
        closed=closed,
    )


async def default_hours(day: date, db: Db) -> DefaultHoursOut:
    hours = await load_hours(db)
    await db.commit()
    return DefaultHoursOut(
        date=day,
        segments={s: [session_out(x) for x in hours[s].sessions_on(day)] for s in SHOWN_SEGMENTS},
    )
