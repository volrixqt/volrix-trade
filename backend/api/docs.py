from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ..services.access.auth import current_user
from ..services.system import docs as service

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)], include_in_schema=False)


@router.get("/openapi.json")
async def openapi(request: Request) -> dict[str, Any]:
    return await service.openapi(request)


@router.get("/docs")
async def docs(request: Request) -> HTMLResponse:
    return await service.docs(request)
