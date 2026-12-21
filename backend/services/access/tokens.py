from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import HTTPException, Request, Response, status

from ...database import tokens as queries
from ...database.session import Db, utcnow
from ...models import ApiToken
from ...schemas.tokens import NewTokenOut, TokenConfirm, TokenIn, TokenOut
from ..updates import post_update
from .auth import API_TOKEN_PREFIX, FULL, Owner, SessionOwner
from .security import hash_token
from .two_factor import confirm_owner

MAX_TOKENS = 20
CAN = {
    "read": "It can read everything you can see in the app and can't change anything.",
    "full": "It can do everything you can in the app, including live trading.",
}


def token_out(row: ApiToken) -> TokenOut:
    return TokenOut(
        id=row.id,
        name=row.name,
        prefix=row.prefix,
        scope=row.scope if row.scope in CAN else FULL,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
        expired=row.expires_at is not None and row.expires_at <= utcnow(),
    )


async def list_tokens(db: Db, owner: Owner) -> list[TokenOut]:
    rows = await queries.tokens_of(db, owner.id)
    return [token_out(row) for row in rows]


async def check_room(db: Db, user_id: int, replacing: int | None = None) -> None:
    ids = set(await queries.token_ids_of(db, user_id))
    if len(ids - {replacing}) >= MAX_TOKENS:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"You already have {MAX_TOKENS} tokens; revoke one first."
        )


async def mint_token(
    db: Db,
    user_id: int,
    name: str,
    scope: str,
    expires_in_days: int | None = None,
    note: str = "",
    replacing: int | None = None,
) -> tuple[ApiToken, str]:
    old = await queries.token_by_id(db, replacing) if replacing is not None else None
    if old is not None and old.user_id == user_id:
        await queries.delete_token(db, old)
        await db.flush()
    await check_room(db, user_id)
    token = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = utcnow()
    row = ApiToken(
        user_id=user_id,
        name=name,
        prefix=token[:10],
        token_hash=hash_token(token),
        scope=scope,
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
    )
    queries.add_token(db, row)
    await db.flush()
    lasts = f" It stops working in {expires_in_days} days." if expires_in_days else ""
    await post_update(
        db,
        level="warning" if scope == FULL else "info",
        category="security",
        title=f"API token created: {name}",
        message=f"{CAN[scope]}{lasts}{note} Revoke it in Settings if it leaks.",
    )
    return row, token


async def create_token(body: TokenIn, request: Request, db: Db, owner: SessionOwner) -> NewTokenOut:
    await confirm_owner(request, db, owner, body.password, body.code)
    row, token = await mint_token(db, owner.id, body.name, body.scope, body.expires_in_days)
    await db.commit()
    return NewTokenOut(**token_out(row).model_dump(), token=token)


async def revoke_token(
    token_id: int, body: TokenConfirm, request: Request, db: Db, owner: SessionOwner
) -> Response:
    await confirm_owner(request, db, owner, body.password, body.code)
    row = await queries.token_by_id(db, token_id)
    if row is None or row.user_id != owner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This token doesn't exist.")
    name = row.name
    await queries.delete_token(db, row)
    await post_update(db, level="info", category="security", title=f"API token revoked: {name}")
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
