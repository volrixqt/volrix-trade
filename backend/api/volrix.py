from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status

from ..database.session import Db
from ..schemas.volrix import (
    AccountOut,
    CallbackIn,
    CallbackOut,
    ChatActionsOut,
    ChatIn,
    ConnectIn,
    DraftsOut,
    FileIn,
    ImportedOut,
    LinkIn,
)
from ..services.access.auth import current_user, session_owner
from ..services.volrix import volrix

router = APIRouter(prefix="/api/volrix", dependencies=[Depends(current_user)])


@router.get("/accounts")
async def list_accounts(request: Request, db: Db) -> list[AccountOut]:
    return await volrix.list_accounts(request, db)


@router.post("/connect")
async def connect(body: ConnectIn, request: Request, db: Db) -> dict[str, str]:
    return await volrix.connect(body, request, db)


@router.post("/callback")
async def callback(body: CallbackIn, request: Request, db: Db) -> CallbackOut:
    return await volrix.callback(body, request, db)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect(account_id: int, request: Request, db: Db) -> None:
    return await volrix.disconnect(account_id, request, db)


@router.put("/accounts/{account_id}/chat", dependencies=[Depends(session_owner)])
async def set_chat_mode(account_id: int, body: ChatIn, request: Request, db: Db) -> AccountOut:
    return await volrix.set_chat_mode(account_id, body, request, db)


@router.get("/chat/actions")
async def list_chat_actions(
    request: Request,
    db: Db,
    account_id: int | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> ChatActionsOut:
    return await volrix.list_chat_actions(request, db, account_id, limit, offset)


@router.get("/accounts/{account_id}/strategies")
async def list_strategies(
    account_id: int,
    request: Request,
    db: Db,
    search: str = Query("", max_length=100),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await volrix.list_strategies(account_id, request, db, search, limit, offset)


@router.post("/accounts/{account_id}/strategies/{strategy_id}/import", status_code=status.HTTP_201_CREATED)
async def import_strategy(account_id: int, strategy_id: str, request: Request, db: Db) -> ImportedOut:
    return await volrix.import_strategy(account_id, strategy_id, request, db)


@router.post("/drafts/file")
async def draft_from_file(body: FileIn, db: Db) -> DraftsOut:
    return await volrix.draft_from_file(body, db)


@router.post("/drafts/link")
async def draft_from_link(body: LinkIn, request: Request, db: Db) -> DraftsOut:
    return await volrix.draft_from_link(body, request, db)


@router.get("/accounts/{account_id}/strategies/{strategy_id}/draft")
async def draft_from_account(account_id: int, strategy_id: str, request: Request, db: Db) -> DraftsOut:
    return await volrix.draft_from_account(account_id, strategy_id, request, db)
