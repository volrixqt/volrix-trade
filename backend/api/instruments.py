from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status

from ..database.session import Db
from ..schemas.instruments import InstrumentOut, RefreshIn, SearchOut, StatusOut
from ..services.access.auth import current_user
from ..services.instruments import instruments
from .instrument_discovery import router as discovery_router

router = APIRouter(prefix="/api/instruments", dependencies=[Depends(current_user)])


@router.get("/status")
async def instrument_status(request: Request, db: Db) -> StatusOut:
    return await instruments.instrument_status(request, db)


@router.post("/refresh", status_code=status.HTTP_202_ACCEPTED)
async def refresh_instruments(request: Request, db: Db, body: RefreshIn | None = None) -> StatusOut:
    return await instruments.refresh_instruments(request, db, body)


@router.get("/search")
async def search_instruments(
    q: str = Query("", max_length=80),
    segment: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> SearchOut:
    return await instruments.search_instruments(q, segment, limit)


router.include_router(discovery_router)


@router.get("/{key}")
async def read_instrument(key: str) -> InstrumentOut:
    return await instruments.read_instrument(key)
