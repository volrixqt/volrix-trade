from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.kill_switch import KillIn, KillOut
from ..services.access.auth import current_user
from ..services.monitor import kill_switch as service

router = APIRouter(prefix="/api/monitor", dependencies=[Depends(current_user)])


@router.post("/kill-switch")
async def kill_switch(body: KillIn, request: Request, db: Db) -> KillOut:
    return await service.kill_switch(body, request, db)
