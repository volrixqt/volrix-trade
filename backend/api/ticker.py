from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from ..database.session import Db
from ..schemas.ticker import TickerIn
from ..services.access.auth import current_user
from ..services.ticker import ticker

router = APIRouter(prefix="/api/ticker", dependencies=[Depends(current_user)])


@router.get("")
async def read_ticker(request: Request, db: Db) -> dict[str, Any]:
    return await ticker.read_ticker(request, db)


@router.put("")
async def save_ticker(body: TickerIn, db: Db) -> dict[str, Any]:
    return await ticker.save_ticker(body, db)


@router.delete("")
async def reset_ticker(request: Request, db: Db) -> dict[str, Any]:
    return await ticker.reset_ticker(request, db)


@router.get("/straddles")
async def list_straddles(request: Request) -> dict[str, Any]:
    return await ticker.list_straddles(request)


@router.get("/universe")
async def streamed_universe(request: Request) -> dict[str, Any]:
    return await ticker.streamed_universe(request)


@router.get("/search")
async def search_symbols(request: Request, q: str = Query("", max_length=80)) -> dict[str, Any]:
    return await ticker.search_symbols(request, q)


@router.get("/stream")
async def stream(
    request: Request,
    symbols: str = Query("", max_length=1200),
    straddles: str = Query("", max_length=600),
) -> StreamingResponse:
    return await ticker.stream(request, symbols, straddles)
