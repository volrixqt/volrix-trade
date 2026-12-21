from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.accounts_bulk import BulkIn, BulkOut
from ..services.access.auth import current_user
from ..services.accounts import accounts_bulk

router = APIRouter(prefix="/api/accounts", dependencies=[Depends(current_user)])


@router.post("/bulk")
async def bulk(body: BulkIn, request: Request, db: Db) -> BulkOut:
    return await accounts_bulk.bulk(body, request, db)
