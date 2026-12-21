from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..database.session import Db
from ..schemas.stream_live import ControlIn, MarketDataIn
from ..services.access.auth import current_user
from ..services.streams import stream_live, stream_live_settings

router = APIRouter(prefix="/api/streams/live", dependencies=[Depends(current_user)])
settings_router = APIRouter(prefix="/api/settings/market-data", dependencies=[Depends(current_user)])


@router.get("/status")
async def live_status(request: Request, db: Db) -> dict[str, Any]:
    return await stream_live.live_status(request, db)


@router.post("/control")
async def live_control(body: ControlIn, request: Request) -> dict[str, Any]:
    return await stream_live.live_control(body, request)


@router.get("/instruments")
async def live_instruments(request: Request, q: str = Query("", max_length=80)) -> dict[str, Any]:
    return await stream_live.live_instruments(request, q)


@router.get("/candles")
async def live_candles(
    request: Request,
    key: str = Query(..., max_length=40),
    limit: int = Query(10, ge=1, le=1440),
    day: date | None = None,
) -> dict[str, Any]:
    return await stream_live.live_candles(request, key, limit, day)


@router.get("/greeks")
async def live_greeks(
    request: Request,
    key: str = Query(..., max_length=40),
    start: int | None = Query(None, ge=0),
    end: int | None = Query(None, ge=0),
    limit: int = Query(375, ge=1, le=1500),
    day: date | None = None,
) -> dict[str, Any]:
    return await stream_live.live_greeks(request, key, start, end, limit, day)


@settings_router.get("")
async def read_market_data(db: Db) -> dict[str, Any]:
    return await stream_live_settings.read_market_data(db)


@settings_router.put("")
async def save_market_data(body: MarketDataIn, request: Request, db: Db) -> dict[str, Any]:
    return await stream_live_settings.save_market_data(body, request, db)
