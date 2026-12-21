from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from ..database.session import Db
from ..schemas.monitor import ConfirmIn, EntriesIn, PinsIn, PinsOut
from ..services.access.auth import current_user
from ..services.monitor import monitor

router = APIRouter(prefix="/api/monitor", dependencies=[Depends(current_user)])
accounts_router = APIRouter(prefix="/api/accounts", dependencies=[Depends(current_user)])


@router.get("/pins")
async def read_pins(db: Db) -> PinsOut:
    return await monitor.read_pins(db)


@router.put("/pins")
async def save_pins(body: PinsIn, db: Db) -> PinsOut:
    return await monitor.save_pins(body, db)


@router.get("/summary")
async def read_summary(request: Request, db: Db) -> dict[str, Any]:
    return await monitor.read_summary(request, db)


@router.get("/stream")
async def stream(request: Request, db: Db) -> StreamingResponse:
    return await monitor.stream(request, db)


@router.post("/entries")
async def pause_entries(body: EntriesIn, request: Request, db: Db) -> dict[str, Any]:
    return await monitor.pause_entries(body, request, db)


@accounts_router.post("/{account_id}/squareoff")
async def squareoff_account(account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await monitor.squareoff_account(account_id, request, db)


@router.post("/squareoff-all")
async def squareoff_everything(body: ConfirmIn, request: Request, db: Db) -> dict[str, Any]:
    return await monitor.squareoff_everything(body, request, db)
