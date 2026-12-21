from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.calendar_days import DayChangeIn, DayChangeOut
from ..services.access.auth import Owner, current_user
from ..services.calendar import calendar_days

router = APIRouter(prefix="/api/calendar/days", dependencies=[Depends(current_user)])


@router.get("/{day}")
async def read_day_change(day: date, db: Db) -> DayChangeOut:
    return await calendar_days.read_day_change(day, db)


@router.put("/{day}")
async def change_day(day: date, body: DayChangeIn, request: Request, db: Db, owner: Owner) -> DayChangeOut:
    return await calendar_days.change_day(day, body, request, db, owner)
