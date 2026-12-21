from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from ..database.session import Db
from ..schemas.history import ControlIn
from ..services.access.auth import current_user
from ..services.history import history
from ..services.history.history import DAILY_LIMIT, DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(prefix="/api/history", dependencies=[Depends(current_user)])
candles_router = APIRouter(prefix="/api/candles", dependencies=[Depends(current_user)])


@router.get("/status")
async def history_status(request: Request, db: Db) -> dict[str, Any]:
    return await history.history_status(request, db)


@router.post("/control")
async def history_control(body: ControlIn, request: Request) -> dict[str, Any]:
    return await history.history_control(body, request)


@router.get("/instruments")
async def history_instruments(
    request: Request,
    kind: str | None = Query(None, max_length=20),
    q: str = Query("", max_length=80),
    wanted: bool | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await history.history_instruments(request, kind, q, wanted, limit, offset)


@router.delete("/instruments")
async def delete_history(
    request: Request,
    db: Db,
    scope: Literal["unwanted"] | None = None,
    key: str | None = Query(None, max_length=40),
) -> dict[str, Any]:
    return await history.delete_history(request, db, scope, key)


@router.get("/daily")
async def daily_candles(
    request: Request,
    underlying: str | None = Query(None, max_length=40),
    key: str | None = Query(None, max_length=40),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=DAILY_LIMIT),
) -> dict[str, Any]:
    return await history.daily_candles(request, underlying, key, segment, start, end, limit)


@candles_router.get("")
async def candles(
    request: Request,
    key: str = Query(..., max_length=40),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> dict[str, Any]:
    return await history.candles(request, key, start, end, limit)


@router.get("/continuous")
async def continuous_series(request: Request) -> dict[str, Any]:
    return await history.continuous_series(request)


@candles_router.get("/continuous")
async def continuous_candles(
    request: Request,
    underlying: str = Query(..., max_length=40),
    rank: int = Query(1),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> dict[str, Any]:
    return await history.continuous_candles(request, underlying, rank, segment, start, end, limit)


@candles_router.get(
    "/straddle",
    description=(
        "ATM straddle candles of one option expiry: stored history,\n"
        "then today's live minutes from Redis. Without ``expiry`` the nearest stored expiry on or\n"
        "after today is used (else the latest)."
    ),
)
async def straddle_candles(
    request: Request,
    underlying: str = Query(..., max_length=40),
    expiry: str | None = Query(None, max_length=20),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> dict[str, Any]:
    return await history.straddle_candles(request, underlying, expiry, segment, start, end, limit)
