from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status

from ..database.session import Db
from ..schemas.tokens import NewTokenOut, TokenConfirm, TokenIn, TokenOut
from ..services.access import tokens
from ..services.access.auth import Owner, SessionOwner, current_user

router = APIRouter(prefix="/api/tokens", dependencies=[Depends(current_user)])


@router.get("")
async def list_tokens(db: Db, owner: Owner) -> list[TokenOut]:
    return await tokens.list_tokens(db, owner)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_token(body: TokenIn, request: Request, db: Db, owner: SessionOwner) -> NewTokenOut:
    return await tokens.create_token(body, request, db, owner)


@router.post("/{token_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: int, body: TokenConfirm, request: Request, db: Db, owner: SessionOwner
) -> Response:
    return await tokens.revoke_token(token_id, body, request, db, owner)
