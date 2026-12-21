from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..database.session import Db
from ..schemas.domain import DomainIn
from ..services.access.auth import current_user
from ..services.domain import domain as service

router = APIRouter(prefix="/api/settings/domain", dependencies=[Depends(current_user)])
internal_router = APIRouter(prefix="/internal/caddy")


@router.get("")
async def read_domain(db: Db) -> dict[str, Any]:
    return await service.read_domain(db)


@router.put("")
async def link_domain(body: DomainIn, db: Db) -> dict[str, Any]:
    return await service.link_domain(body, db)


@router.delete("")
async def unlink_domain(db: Db) -> dict[str, Any]:
    return await service.unlink_domain(db)


@router.post("/check")
async def check_domain(db: Db) -> dict[str, Any]:
    return await service.check_domain(db)


@internal_router.get("/ask", include_in_schema=False)
async def caddy_ask(request: Request, domain: str = Query("", max_length=300)) -> dict[str, bool]:
    return await service.caddy_ask(request, domain)
