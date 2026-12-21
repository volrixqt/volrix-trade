from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.performance import Basis, BrokerageIn, BuildIn, CapitalIn, ManualExitIn, Mode, TradeOut
from ..services.access.auth import current_user
from ..services.performance import performance

router = APIRouter(prefix="/api/performance", dependencies=[Depends(current_user)])


@router.get("/scopes")
async def scopes(db: Db) -> dict[str, Any]:
    return await performance.scopes(db)


@router.get("/report")
async def report(
    db: Db,
    strategy_id: int | None = None,
    account_id: int | None = None,
    mode: Mode | None = None,
    currency: str | None = None,
    basis: Basis = "net",
    start: date | None = None,
    end: date | None = None,
    capital: float | None = None,
    exclude: str | None = None,
) -> dict[str, Any]:
    return await performance.report(db, strategy_id, account_id, mode, currency, basis, start, end, capital, exclude)


@router.get("/trades", response_model=list[TradeOut])
async def trades(
    db: Db,
    strategy_id: int | None = None,
    account_id: int | None = None,
    mode: Mode | None = None,
    currency: str | None = None,
    start: date | None = None,
    end: date | None = None,
    limit: int = 2000,
    offset: int = 0,
) -> list[TradeOut]:
    return await performance.trades(db, strategy_id, account_id, mode, currency, start, end, limit, offset)


@router.get("/trades/{trade_id}", response_model=TradeOut)
async def trade(trade_id: int, db: Db, currency: str | None = None) -> TradeOut:
    return await performance.trade(trade_id, db, currency)


@router.post("/build")
async def build(body: BuildIn, request: Request, db: Db) -> dict[str, Any]:
    return await performance.build(body, request, db)


@router.put("/capital")
async def save_capital(body: CapitalIn, db: Db) -> dict[str, Any]:
    return await performance.save_capital(body, db)


@router.get("/brokerage")
async def brokerage_all(db: Db) -> list[dict[str, Any]]:
    return await performance.brokerage_all(db)


@router.put("/brokerage/{account_id}")
async def save_brokerage(account_id: int, body: BrokerageIn, db: Db) -> dict[str, Any]:
    return await performance.save_brokerage(account_id, body, db)


@router.get("/unattended")
async def unattended_list(db: Db) -> list[dict[str, Any]]:
    return await performance.unattended_list(db)


@router.put("/unattended/{leg_uid}/{account_id}")
async def unattended_close(leg_uid: str, account_id: int, body: ManualExitIn, db: Db) -> dict[str, Any]:
    return await performance.unattended_close(leg_uid, account_id, body, db)


@router.delete("/unattended/{leg_uid}/{account_id}", status_code=204)
async def unattended_reopen(leg_uid: str, account_id: int, db: Db) -> None:
    return await performance.unattended_reopen(leg_uid, account_id, db)
