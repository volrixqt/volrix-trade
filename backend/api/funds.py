from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.envelope import Envelope
from ..schemas.funds import AccountFundsOut, FundsSettingsIn, FundsSettingsOut
from ..services.access.auth import current_user
from ..services.accounts import funds

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])
settings_router = APIRouter(prefix="/api/settings/funds", dependencies=[Depends(current_user)])


@router.get("/funds", response_model=Envelope[list[AccountFundsOut]])
async def all_funds(request: Request, db: Db) -> Envelope:
    return await funds.all_funds(request, db)


@router.get("/accounts/{account_id}/funds", response_model=Envelope[AccountFundsOut])
async def account_funds(account_id: int, request: Request, db: Db) -> Envelope:
    return await funds.account_funds(account_id, request, db)


@settings_router.get("")
async def funds_settings(db: Db) -> FundsSettingsOut:
    return await funds.funds_settings(db)


@settings_router.put("")
async def update_funds_settings(body: FundsSettingsIn, db: Db) -> FundsSettingsOut:
    return await funds.update_funds_settings(body, db)
