from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from ..database.session import Db
from ..schemas.strategy_controls import BulkIn, BulkOut, ControlsOut, EntriesIn, LinkIn, LinkPatch
from ..services.access.auth import current_user
from ..services.strategies import strategy_controls as service

router = APIRouter(prefix="/api/strategies", dependencies=[Depends(current_user)])


@router.get("/{strategy_id}/accounts")
async def read_controls(strategy_id: int, db: Db) -> ControlsOut:
    return await service.read_controls(strategy_id, db)


@router.post("/{strategy_id}/accounts", status_code=status.HTTP_201_CREATED)
async def add_account(strategy_id: int, body: LinkIn, request: Request, db: Db) -> ControlsOut:
    return await service.add_account(strategy_id, body, request, db)


@router.patch("/{strategy_id}/accounts/{account_id}")
async def edit_account(
    strategy_id: int, account_id: int, body: LinkPatch, request: Request, db: Db
) -> ControlsOut:
    return await service.edit_account(strategy_id, account_id, body, request, db)


@router.delete("/{strategy_id}/accounts/{account_id}")
async def remove_account(strategy_id: int, account_id: int, request: Request, db: Db) -> ControlsOut:
    return await service.remove_account(strategy_id, account_id, request, db)


@router.post("/{strategy_id}/entries")
async def set_entries(strategy_id: int, body: EntriesIn, request: Request, db: Db) -> ControlsOut:
    return await service.set_entries(strategy_id, body, request, db)


@router.post("/bulk")
async def bulk(body: BulkIn, request: Request, db: Db) -> BulkOut:
    return await service.bulk(body, request, db)


@router.post("/{strategy_id}/accounts/{account_id}/squareoff")
async def squareoff_strategy_account(strategy_id: int, account_id: int, request: Request, db: Db) -> dict:
    return await service.squareoff_strategy_account(strategy_id, account_id, request, db)
