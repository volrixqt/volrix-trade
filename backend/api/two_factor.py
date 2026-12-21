from fastapi import APIRouter, Request, Response, status

from ..database.session import Db
from ..schemas.auth import UserOut
from ..schemas.two_factor import (
    CodeIn,
    PasswordCodeIn,
    PasswordIn,
    RecoveryCodesOut,
    SetupOut,
    TwoFactorStatus,
    VerifyIn,
)
from ..services.access import two_factor
from ..services.access.auth import Owner

router = APIRouter(prefix="/api/auth")


@router.get("/2fa")
async def two_factor_status(owner: Owner) -> TwoFactorStatus:
    return await two_factor.two_factor_status(owner)


@router.post("/2fa/setup")
async def start_setup(body: PasswordIn, request: Request, owner: Owner, db: Db) -> SetupOut:
    return await two_factor.start_setup(body, request, owner, db)


@router.post("/2fa/enable")
async def enable(body: CodeIn, request: Request, owner: Owner, db: Db) -> RecoveryCodesOut:
    return await two_factor.enable(body, request, owner, db)


@router.post("/2fa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def disable(body: PasswordCodeIn, request: Request, owner: Owner, db: Db) -> Response:
    return await two_factor.disable(body, request, owner, db)


@router.post("/2fa/recovery-codes")
async def renew_recovery_codes(
    body: PasswordCodeIn, request: Request, owner: Owner, db: Db
) -> RecoveryCodesOut:
    return await two_factor.renew_recovery_codes(body, request, owner, db)


@router.post("/login/verify")
async def verify_login(body: VerifyIn, request: Request, response: Response, db: Db) -> UserOut:
    return await two_factor.verify_login(body, request, response, db)
