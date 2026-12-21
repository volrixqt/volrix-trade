from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.schedules import SchedulesIn, SchedulesOut
from ..services import schedules
from ..services.access.auth import current_user

router = APIRouter(prefix="/api/settings/schedules", dependencies=[Depends(current_user)])


@router.get("")
async def read_schedules(request: Request, db: Db) -> SchedulesOut:
    return await schedules.read_schedules(request, db)


@router.put("")
async def save_schedules(body: SchedulesIn, request: Request, db: Db) -> SchedulesOut:
    return await schedules.save_schedules(body, request, db)
