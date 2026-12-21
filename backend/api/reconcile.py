from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.book import MaxAge
from ..schemas.reconcile import Day, ReconcileOut
from ..services.access.auth import current_user
from ..services.trading import reconcile as service

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/reconcile", response_model=list[ReconcileOut])
async def reconcile_all(
    request: Request, db: Db, day: date | None = Day, max_age_ms: int = MaxAge
) -> list[ReconcileOut]:
    return await service.reconcile_all(request, db, day, max_age_ms)


@router.get("/accounts/{account_id}/reconcile", response_model=ReconcileOut)
async def reconcile_account(
    account_id: int, request: Request, db: Db, day: date | None = Day, max_age_ms: int = MaxAge
) -> ReconcileOut:
    return await service.reconcile_account(account_id, request, db, day, max_age_ms)
