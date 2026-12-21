from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..database.session import Db
from ..schemas.updates import MarkedRead, MarkRead, UnreadCount, UpdatePage
from ..services import updates
from ..services.access.auth import current_user

router = APIRouter(prefix="/api/updates", dependencies=[Depends(current_user)])


@router.get("")
async def list_updates(
    db: Db,
    level: str | None = None,
    category: str | None = None,
    unread: bool = False,
    account_id: int | None = None,
    before: int | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> UpdatePage:
    return await updates.list_updates(db, level, category, unread, account_id, before, limit)


@router.get("/unread-count")
async def unread_count(db: Db) -> UnreadCount:
    return await updates.unread_count(db)


@router.post("/read")
async def mark_read(body: MarkRead, db: Db) -> MarkedRead:
    return await updates.mark_read(body, db)
