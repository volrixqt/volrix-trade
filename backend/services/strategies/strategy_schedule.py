from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core.catalog.instrument_catalog import Catalog, NoInstruments
from core.scheduling.market_calendar import IST, ist_now, ist_today
from core.strategies.schedule import day_field, day_overrides_key

from ...database import strategy_schedule as queries
from ...database.calendar_store import load_calendar
from ...database.session import Db, utcnow
from ...models import Strategy, StrategyAccount, StrategyDayOverride
from ...schemas.strategy_schedule import (
    BulkIn,
    DayEntry,
    DaysIn,
    OverrideIn,
    PreviewDay,
    PreviewOut,
    ScheduleDay,
    ScheduleOut,
)
from ..accounts.accounts_schedule import login_schedule
from ..instruments.instrument_discovery import catalogs
from ..schedules import load_times
from .spec import strategy_kind
from .strategy_schedule_calendar import day_events, day_jobs, market_days
from .strategy_schedule_plan import (
    NEXT_LOOKAHEAD,
    WEEKDAYS,
    next_session,
    option_expiries,
    plan_day,
    proposed_rule,
    rule_label,
    strategy_days,
    strategy_rule,
    strategy_segment,
    strategy_symbol,
)

log = logging.getLogger("volrix.strategies")

MAX_DAYS = 92
DTE_LOOKAHEAD = 120


async def _catalog() -> Catalog | None:
    try:
        return await asyncio.to_thread(catalogs.get)
    except NoInstruments:
        return None


async def next_sessions(
    db: AsyncSession, strategies: list[Strategy], now: datetime | None = None
) -> dict[int, dict[str, datetime]]:
    wanted = [s for s in strategies if s.desired_state == "running"]
    if not wanted:
        return {}
    now = (now or ist_now()).astimezone(IST)
    first = now.date()
    last = first + timedelta(days=NEXT_LOOKAHEAD)
    calendar = await load_calendar(db, first - timedelta(days=1), last + timedelta(days=DTE_LOOKAHEAD))
    rows = await queries.overrides_of_strategies(db, [s.id for s in wanted], first, last)
    overrides: dict[int, dict[date, StrategyDayOverride]] = {}
    for row in rows:
        overrides.setdefault(row.strategy_id, {})[row.day] = row
    dte = any((s.params or {}).get("trading_days_by") == "dte" for s in wanted)
    catalog = await _catalog() if dte else None
    out: dict[int, dict[str, datetime]] = {}
    for strategy in wanted:
        params = strategy.params or {}
        segment = strategy_segment(params)
        expiries = (
            option_expiries(catalog, strategy_symbol(params), segment)
            if params.get("trading_days_by") == "dte"
            else []
        )
        found = next_session(strategy, segment, calendar, expiries, overrides.get(strategy.id, {}), now)
        if found is not None:
            out[strategy.id] = {"start": found[0], "end": found[1]}
    return out


async def read_schedule(
    db: Db, start: date | None = None, days: int = Query(35, ge=1, le=MAX_DAYS)
) -> ScheduleOut:
    today = ist_today()
    first = start or today
    last = first + timedelta(days=days - 1)
    calendar = await load_calendar(db, first - timedelta(days=1), last + timedelta(days=DTE_LOOKAHEAD))
    strategies = list(await queries.strategies_by_name(db))
    rows = await queries.overrides_between(db, first, last)
    overrides = {(row.strategy_id, row.day): row for row in rows}
    events = list(await queries.events_between(db, first, last))
    times = await load_times(db)
    logins = [login_schedule(account) for account in await queries.auto_login_accounts(db)]
    delta = bool(await queries.enabled_delta_selection_id(db))
    await db.commit()
    catalog = await _catalog()
    segments = {s.id: strategy_segment(s.params or {}) for s in strategies}
    expiries = {
        s.id: option_expiries(catalog, strategy_symbol(s.params or {}), segments[s.id])
        for s in strategies
        if (s.params or {}).get("trading_days_by") == "dte"
    }
    out_days = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        out_days.append(
            ScheduleDay(
                date=day,
                weekday=WEEKDAYS[day.weekday()],
                today=day == today,
                markets=market_days(calendar, day),
                events=day_events(events, day),
                jobs=day_jobs(calendar, day, times, logins, delta),
                entries=[
                    plan_day(
                        s, segments[s.id], calendar, expiries.get(s.id, []), overrides.get((s.id, day)), day
                    )
                    for s in strategies
                ],
            )
        )
    links = await queries.all_links(db)
    by_strategy: dict[int, list[StrategyAccount]] = {}
    for link in links:
        by_strategy.setdefault(link.strategy_id, []).append(link)
    brokers = dict((await queries.account_brokers(db)).tuples().all())
    await db.commit()
    return ScheduleOut(
        today=today,
        start=first,
        strategies=[strategy_rule(s, strategy_kind(by_strategy.get(s.id, []), brokers)) for s in strategies],
        days=out_days,
    )


async def _mirror(request: Request, strategy_id: int, day: date, action: str | None) -> None:
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        return
    key = day_overrides_key(strategy_id)
    try:
        if action is None:
            await redis.hdel(key, day_field(day))
        else:
            await redis.hset(key, day_field(day), action)
    except Exception as exc:
        log.warning("Couldn't mirror the calendar change to Redis (%s)", type(exc).__name__)


async def _strategy(db: AsyncSession, strategy_id: int) -> Strategy:
    strategy = await queries.strategy_by_id(db, strategy_id)
    if strategy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This strategy doesn't exist.")
    return strategy


async def set_many(day: date, body: BulkIn, request: Request, db: Db) -> dict[str, int]:
    if day < ist_today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose today or a later date.")
    ids = set(await queries.strategy_ids(db))
    wanted = (
        [sid for sid in dict.fromkeys(body.strategy_ids) if sid in ids] if body.strategy_ids else sorted(ids)
    )
    if body.action == "clear":
        await queries.delete_overrides_on(db, day, wanted)
    else:
        existing = {row.strategy_id: row for row in await queries.overrides_on(db, day, wanted)}
        note = " ".join(body.note.split())[:200]
        for sid in wanted:
            row = existing.get(sid)
            if row is None:
                row = StrategyDayOverride(strategy_id=sid, day=day, created_at=utcnow())
                queries.add_override(db, row)
            row.action = body.action
            row.note = note
    await db.commit()
    for sid in wanted:
        await _mirror(request, sid, day, None if body.action == "clear" else body.action)
    return {"changed": len(wanted)}


async def preview_rule(
    strategy_id: int,
    db: Db,
    by: str | None = None,
    values: str = "",
    start: date | None = None,
    days: int = Query(35, ge=1, le=MAX_DAYS),
) -> PreviewOut:
    strategy = await _strategy(db, strategy_id)
    rule = proposed_rule(strategy, by, values)
    current = strategy_days(strategy)
    today = ist_today()
    first = max(start or today, today)
    last = first + timedelta(days=days - 1)
    calendar = await load_calendar(db, first - timedelta(days=1), last + timedelta(days=DTE_LOOKAHEAD))
    rows = await queries.overrides_of(db, strategy_id, first, last)
    overrides = {row.day: row for row in rows}
    await db.commit()
    params = strategy.params or {}
    segment = strategy_segment(params)
    dte = "dte" in (rule[0], current[0])
    expiries = option_expiries(await _catalog(), strategy_symbol(params), segment) if dte else []
    out = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        override = overrides.get(day)
        out.append(
            PreviewDay(
                date=day,
                weekday=WEEKDAYS[day.weekday()],
                today=day == today,
                current=plan_day(strategy, segment, calendar, expiries, override, day, current),
                proposed=plan_day(strategy, segment, calendar, expiries, override, day, rule),
                was=plan_day(strategy, segment, calendar, expiries, None, day, current).state,
                rule=plan_day(strategy, segment, calendar, expiries, None, day, rule).state,
            )
        )
    return PreviewOut(
        strategy_id=strategy_id,
        current_rule=rule_label(*current),
        rule=rule_label(*rule),
        trading_days_by=rule[0],
        trading_days=rule[1],
        days=out,
    )


async def set_days(strategy_id: int, body: DaysIn, request: Request, db: Db) -> dict[str, int]:
    await _strategy(db, strategy_id)
    if any(change.day < ist_today() for change in body.changes):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose today or later dates.")
    wanted = {change.day: change for change in body.changes}
    existing = {row.day: row for row in await queries.overrides_on_days(db, strategy_id, list(wanted))}
    for day, change in wanted.items():
        row = existing.get(day)
        if change.action == "clear":
            if row is not None:
                await queries.delete_override(db, row)
            continue
        if row is None:
            row = StrategyDayOverride(strategy_id=strategy_id, day=day, created_at=utcnow())
            queries.add_override(db, row)
        row.action = change.action
        row.note = " ".join(change.note.split())[:200]
    await db.commit()
    for day, change in wanted.items():
        await _mirror(request, strategy_id, day, None if change.action == "clear" else change.action)
    return {"changed": len(wanted)}


async def set_day(strategy_id: int, day: date, body: OverrideIn, request: Request, db: Db) -> DayEntry:
    strategy = await _strategy(db, strategy_id)
    if day < ist_today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose today or a later date.")
    row = await queries.override_on(db, strategy_id, day)
    if row is None:
        row = StrategyDayOverride(strategy_id=strategy_id, day=day, created_at=utcnow())
        queries.add_override(db, row)
    row.action = body.action
    row.note = " ".join(body.note.split())[:200]
    await db.commit()
    await _mirror(request, strategy_id, day, body.action)
    calendar = await load_calendar(db, day - timedelta(days=1), day + timedelta(days=DTE_LOOKAHEAD))
    await db.commit()
    params = strategy.params or {}
    segment = strategy_segment(params)
    expiries = option_expiries(await _catalog(), strategy_symbol(params), segment)
    return plan_day(strategy, segment, calendar, expiries, row, day)


async def clear_day(strategy_id: int, day: date, request: Request, db: Db) -> None:
    await _strategy(db, strategy_id)
    await queries.delete_override_on(db, strategy_id, day)
    await db.commit()
    await _mirror(request, strategy_id, day, None)


async def mirror_all(redis: Any, db: AsyncSession) -> int:
    if redis is None:
        return 0
    today = ist_today()
    rows = list(await queries.overrides_from(db, today))
    await queries.delete_overrides_before(db, today - timedelta(days=30))
    await db.commit()
    by_strategy: dict[int, dict[str, str]] = {}
    for row in rows:
        by_strategy.setdefault(row.strategy_id, {})[day_field(row.day)] = row.action
    ids = list(await queries.strategy_ids(db))
    for strategy_id in ids:
        key = day_overrides_key(strategy_id)
        await redis.delete(key)
        if by_strategy.get(strategy_id):
            await redis.hset(key, mapping=by_strategy[strategy_id])
    return len(rows)
