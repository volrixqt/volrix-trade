from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..services.access.auth import current_user
from ..services.system import system

router = APIRouter(prefix="/api/system", dependencies=[Depends(current_user)])


@router.get("")
async def read_system(request: Request) -> dict[str, Any]:
    return await system.read_system(request)
