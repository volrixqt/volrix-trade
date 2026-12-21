from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from ..database.session import Db
from ..schemas.oauth import AuthorizeIn, AuthorizeOut, AuthorizeQuery, RedirectOut
from ..services.access import oauth
from ..services.access.auth import SessionOwner, current_user

router = APIRouter(prefix="/api/oauth", dependencies=[Depends(current_user)])
public_router = APIRouter(include_in_schema=False)


@router.get("/authorize")
async def check_authorize(
    query: Annotated[AuthorizeQuery, Query()], db: Db, owner: SessionOwner
) -> AuthorizeOut:
    return await oauth.check_authorize(query, db, owner)


@router.post("/authorize")
async def authorize(body: AuthorizeIn, request: Request, db: Db, owner: SessionOwner) -> RedirectOut:
    return await oauth.authorize(body, request, db, owner)


@public_router.get("/.well-known/oauth-protected-resource")
@public_router.get("/.well-known/oauth-protected-resource/{path:path}")
async def protected_resource(request: Request) -> JSONResponse:
    return oauth.protected_resource(request)


@public_router.get("/.well-known/oauth-authorization-server")
@public_router.get("/.well-known/oauth-authorization-server/{path:path}")
async def authorization_server(request: Request) -> JSONResponse:
    return oauth.authorization_server(request)


@public_router.post("/oauth/register")
async def register(request: Request, db: Db) -> JSONResponse:
    return await oauth.register(request, db)


@public_router.post("/oauth/token")
async def token(request: Request, db: Db) -> JSONResponse:
    return await oauth.token(request, db)


@public_router.options("/.well-known/oauth-protected-resource")
@public_router.options("/.well-known/oauth-protected-resource/{path:path}")
@public_router.options("/.well-known/oauth-authorization-server")
@public_router.options("/.well-known/oauth-authorization-server/{path:path}")
@public_router.options("/oauth/register")
@public_router.options("/oauth/token")
async def preflight() -> Response:
    return oauth.preflight()
