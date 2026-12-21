from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException, status

from core.catalog.instrument_catalog import Catalog
from core.scheduling.market_calendar import IST, Calendar, session_end
from core.strategies.schedule import RUN, SKIP
from core.streams.delta import DELTA_CRYPTO
from core.streams.resolve import INDEX_OPTIONS, INDEX_UNDERLYINGS

from ...models import Strategy, StrategyDayOverride
from ...schemas.strategy_schedule import DayEntry, DayState, StrategyRule
from ..streams.needs import COMMODITIES, kind_of, underlying_name
from .spec import DAYS_BY, MAX_DTE, kind_mode

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
NEXT_LOOKAHEAD = 31


def strategy_symbol(params: dict[str, Any]) -> str:
    symbols = params.get("symbols") or []
    return str(params.get("symbol") or (symbols[0] if symbols else "") or "").strip().upper()


def strategy_segment(params: dict[str, Any]) -> str:
    segment = str(params.get("segment") or "").strip().upper()
    if segment:
        return segment
    name = strategy_symbol(params)
    kind = kind_of(name, None)
    if kind == DELTA_CRYPTO:
        return "DELTA_FO"
    if kind == COMMODITIES:
        return "MCX_FO"
    return INDEX_UNDERLYINGS.get(name, "NSE_FO")


def strategy_market(symbol: str, segment: str) -> Literal["indices", "stocks", "mcx", "delta"]:
    kind = kind_of(symbol, segment)
    if kind == DELTA_CRYPTO:
        return "delta"
    if kind == COMMODITIES:
        return "mcx"
    return "indices" if kind == INDEX_OPTIONS else "stocks"


def rule_label(by: str, days: list[int]) -> str:
    if by == "days":
        return ", ".join(WEEKDAYS[d] for d in sorted(days) if 0 <= d < 7) or "No weekday"
    if by == "dte":
        values = sorted(abs(int(d)) for d in days)
        joined = ", ".join(str(v) for v in values)
        return f"{joined} day{'s' if values != [1] else ''} to expiry"
    return "Every trading day"


def is_open(calendar: Calendar, segment: str, day: date) -> bool:
    try:
        return calendar.day(segment, day).open
    except KeyError:
        return day.weekday() < 5


def option_expiries(catalog: Catalog | None, symbol: str, segment: str) -> list[date]:
    if catalog is None or segment == "DELTA_FO":
        return []
    try:
        fo = segment if segment in ("NSE_FO", "BSE_FO", "MCX_FO") else None
        return sorted(e.expiry for e in catalog.expiries(underlying_name(symbol), fo, "OPT"))
    except Exception:
        return []


def days_to_expiry(calendar: Calendar, segment: str, expiries: list[date], day: date) -> int | None:
    ahead = [e for e in expiries if e >= day]
    if not ahead:
        return None
    expiry = ahead[0]
    count, cursor = 0, day + timedelta(days=1)
    while cursor <= expiry:
        if is_open(calendar, segment, cursor):
            count += 1
        cursor += timedelta(days=1)
    return count


def strategy_days(strategy: Strategy) -> tuple[str, list[int]]:
    params = strategy.params or {}
    return params.get("trading_days_by") or "all", [int(v) for v in params.get("trading_days") or []]


def plan_day(
    strategy: Strategy,
    segment: str,
    calendar: Calendar,
    expiries: list[date],
    override: StrategyDayOverride | None,
    day: date,
    rule: tuple[str, list[int]] | None = None,
) -> DayEntry:
    by, values = rule if rule is not None else strategy_days(strategy)
    action = override.action if override is not None else None
    note = override.note if override is not None else ""

    def entry(state: DayState, reason: str) -> DayEntry:
        return DayEntry(strategy_id=strategy.id, state=state, reason=reason, override=action, note=note)

    if not is_open(calendar, segment, day):
        return entry("closed", f"{segment.replace('_', ' ')} is closed")
    if action == SKIP:
        return entry("skipped", "Skipped for this date")
    if action == RUN:
        return entry("added", "Added for this date")
    if by == "days":
        if day.weekday() in values:
            return entry("runs", rule_label(by, values))
        return entry("off", f"Runs on {rule_label(by, values)}")
    if by == "dte":
        dte = days_to_expiry(calendar, segment, expiries, day)
        if dte is None:
            return entry("unknown", "Days to expiry aren't known yet")
        if dte in {abs(v) for v in values}:
            return entry("runs", f"{dte} day{'s' if dte != 1 else ''} to expiry")
        return entry("off", f"{dte} day{'s' if dte != 1 else ''} to expiry")
    return entry("runs", "Every trading day")


def strategy_rule(strategy: Strategy, kind: str = "none") -> StrategyRule:
    params = strategy.params or {}
    by = params.get("trading_days_by") or "all"
    values = [int(v) for v in params.get("trading_days") or []]
    running = strategy.desired_state == "running"
    symbol, segment = strategy_symbol(params), strategy_segment(params)
    return StrategyRule(
        id=strategy.id,
        name=strategy.name,
        symbol=symbol,
        segment=segment,
        market=strategy_market(symbol, segment),
        mode=kind_mode(kind),
        kind=kind,
        autorun=running and strategy.autorun is not False,
        runs_once=running and strategy.autorun is False,
        autorun_setting=strategy.autorun is not False,
        desired_state=strategy.desired_state,
        state=strategy.state,
        rule=rule_label(by, values),
        trading_days_by=by,
        trading_days=values,
        editable=not running and strategy.state in ("stopped", "crashed", "finished"),
    )


def next_session(
    strategy: Strategy,
    segment: str,
    calendar: Calendar,
    expiries: list[date],
    overrides: dict[date, StrategyDayOverride],
    now: datetime,
    lookahead: int = NEXT_LOOKAHEAD,
) -> tuple[datetime, datetime] | None:
    local = now.astimezone(IST)
    for offset in range(lookahead + 1):
        day = local.date() + timedelta(days=offset)
        entry = plan_day(strategy, segment, calendar, expiries, overrides.get(day), day)
        if entry.state not in ("runs", "added"):
            continue
        try:
            sessions = calendar.day(segment, day).sessions
        except KeyError:
            continue
        if not sessions:
            continue
        end = session_end(day, sessions[-1])
        if end > local:
            return datetime.combine(day, sessions[0].start, IST), end
    return None


def proposed_rule(strategy: Strategy, by: str | None, values: str) -> tuple[str, list[int]]:
    if by is None:
        return strategy_days(strategy)
    if by not in DAYS_BY:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose all, days or dte.")
    try:
        days = sorted({int(part) for part in values.replace(" ", "").split(",") if part})
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Use whole numbers.") from None
    if by == "all":
        return by, []
    if by == "days" and (not days or days[0] < 0 or days[-1] > 6):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose at least one weekday.")
    if by == "dte":
        if strategy_segment(strategy.params or {}) == "DELTA_FO":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "A Delta strategy runs every day or on chosen weekdays, not by days to expiry.",
            )
        if not days or days[0] < 0 or days[-1] > MAX_DTE:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"Use days to expiry from 0 to {MAX_DTE}."
            )
    return by, days
