from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.position_check import PositionCheckIn
from ..services.access.auth import current_user
from ..services.strategies import position_check

router = APIRouter(prefix="/api/settings/position-check", dependencies=[Depends(current_user)])


@router.get("")
async def read_position_check(db: Db) -> dict[str, Any]:
    return await position_check.read_position_check(db)


@router.put("")
async def save_position_check(body: PositionCheckIn, request: Request, db: Db) -> dict[str, Any]:
    return await position_check.save_position_check(body, request, db)
