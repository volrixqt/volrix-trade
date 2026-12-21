from fastapi import APIRouter, Request, Response, status

from ..database.session import Db
from ..schemas.auth import LoginOut, LoginRequest, PasswordChange, SetupRequest, SetupStatus, UserOut
from ..services.access import auth
from ..services.access.auth import (
    Owner,
)

router = APIRouter(prefix="/api")


@router.get("/setup/status")
async def setup_status(db: Db) -> SetupStatus:
    return await auth.setup_status(db)


@router.post("/setup", status_code=status.HTTP_201_CREATED)
async def setup(body: SetupRequest, request: Request, response: Response, db: Db) -> UserOut:
    return await auth.setup(body, request, response, db)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response, db: Db) -> LoginOut:
    return await auth.login(body, request, response, db)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, db: Db) -> Response:
    return await auth.logout(request, db)


@router.get("/auth/me")
async def me(user: Owner) -> UserOut:
    return await auth.me(user)


@router.post("/auth/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(body: PasswordChange, request: Request, user: Owner, db: Db) -> Response:
    return await auth.change_password(body, request, user, db)
