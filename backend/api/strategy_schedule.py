from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query, Request, status

from ..database.session import Db
from ..schemas.strategy_schedule import BulkIn, DayEntry, DaysIn, OverrideIn, PreviewOut, ScheduleOut
from ..services.access.auth import current_user
from ..services.strategies import strategy_schedule as service
from ..services.strategies.strategy_schedule import MAX_DAYS

router = APIRouter(prefix="/api/calendar/strategies", dependencies=[Depends(current_user)])


@router.get("")
async def read_schedule(
    db: Db, start: date | None = None, days: int = Query(35, ge=1, le=MAX_DAYS)
) -> ScheduleOut:
    return await service.read_schedule(db, start, days)


@router.put("/day/{day}")
async def set_many(day: date, body: BulkIn, request: Request, db: Db) -> dict[str, int]:
    return await service.set_many(day, body, request, db)


@router.get("/{strategy_id}/preview")
async def preview_rule(
    strategy_id: int,
    db: Db,
    by: str | None = None,
    values: str = "",
    start: date | None = None,
    days: int = Query(35, ge=1, le=MAX_DAYS),
) -> PreviewOut:
    return await service.preview_rule(strategy_id, db, by, values, start, days)


@router.put("/{strategy_id}/days")
async def set_days(strategy_id: int, body: DaysIn, request: Request, db: Db) -> dict[str, int]:
    return await service.set_days(strategy_id, body, request, db)


@router.put("/{strategy_id}/{day}")
async def set_day(strategy_id: int, day: date, body: OverrideIn, request: Request, db: Db) -> DayEntry:
    return await service.set_day(strategy_id, day, body, request, db)


@router.delete("/{strategy_id}/{day}", status_code=status.HTTP_204_NO_CONTENT)
async def clear_day(strategy_id: int, day: date, request: Request, db: Db) -> None:
    await service.clear_day(strategy_id, day, request, db)
