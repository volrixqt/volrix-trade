from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from ..database.session import Db
from ..schemas.calendar import (
    AutoLoginPlan,
    CalendarOut,
    DayOut,
    DefaultHoursOut,
    HoursIn,
    HoursPage,
    OverrideIn,
    OverrideOut,
    SyncOut,
    TradingDayIn,
    TradingDayOut,
    TradingDaysOut,
)
from ..services.access.auth import Owner, current_user
from ..services.calendar import calendar, calendar_hours, calendar_overrides
from ..services.calendar.calendar import MAX_DAYS

router = APIRouter(prefix="/api/calendar", dependencies=[Depends(current_user)])


@router.get("")
async def read_calendar(
    request: Request,
    db: Db,
    start: date | None = None,
    days: int = Query(30, ge=1, le=MAX_DAYS),
) -> CalendarOut:
    return await calendar.read_calendar(request, db, start, days)


@router.get("/day/{segment}/{day}")
async def read_day(segment: str, day: date, db: Db) -> DayOut:
    return await calendar.read_day(segment, day, db)


@router.post("/sync")
async def run_sync(request: Request, db: Db) -> SyncOut:
    return await calendar.run_sync(request, db)


@router.get("/auto-login")
async def auto_login_plan(db: Db, day: Annotated[date | None, Query(alias="date")] = None) -> AutoLoginPlan:
    return await calendar.auto_login_plan(db, day)


@router.get("/overrides")
async def list_overrides(db: Db, include_past: bool = False) -> list[OverrideOut]:
    return await calendar_overrides.list_overrides(db, include_past)


@router.post("/overrides", status_code=status.HTTP_201_CREATED)
async def create_override(body: OverrideIn, request: Request, db: Db, owner: Owner) -> OverrideOut:
    return await calendar_overrides.create_override(body, request, db, owner)


@router.put("/overrides/{override_id}")
async def update_override(
    override_id: int, body: OverrideIn, request: Request, db: Db, owner: Owner
) -> OverrideOut:
    return await calendar_overrides.update_override(override_id, body, request, db, owner)


@router.delete("/overrides/{override_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_override(override_id: int, request: Request, db: Db) -> None:
    return await calendar_overrides.delete_override(override_id, request, db)


@router.get("/trading-days")
async def list_trading_days(
    db: Db,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    segment: Annotated[list[str] | None, Query()] = None,
) -> TradingDaysOut:
    return await calendar.list_trading_days(db, start, end, segment)


@router.get("/default-hours/{day}")
async def default_hours(day: date, db: Db) -> DefaultHoursOut:
    return await calendar.default_hours(day, db)


@router.post("/trading-days", status_code=status.HTTP_201_CREATED)
async def add_trading_day(body: TradingDayIn, request: Request, db: Db, owner: Owner) -> TradingDayOut:
    return await calendar_overrides.add_trading_day(body, request, db, owner)


@router.delete("/trading-days/{day}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_trading_day(day: date, request: Request, db: Db) -> None:
    return await calendar_overrides.remove_trading_day(day, request, db)


@router.get("/hours")
async def read_hours(db: Db) -> HoursPage:
    return await calendar_hours.read_hours(db)


@router.put("/hours")
async def save_market_hours(body: HoursIn, request: Request, db: Db) -> HoursPage:
    return await calendar_hours.save_market_hours(body, request, db)
