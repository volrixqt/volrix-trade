from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status

from ..database.session import Db
from ..schemas.strategies import (
    CheckIn,
    ExitIn,
    FlatIn,
    ModifyIn,
    PartialExitIn,
    RiskIn,
    RunOut,
    StartIn,
    StopIn,
    StrategyDetail,
    StrategyIn,
    StrategyOut,
)
from ..services.access.auth import current_user
from ..services.strategies import strategies, strategies_legs, strategies_read, strategies_runs

router = APIRouter(prefix="/api/strategies", dependencies=[Depends(current_user)])
legs_router = APIRouter(prefix="/api/legs", dependencies=[Depends(current_user)])


@router.get("")
async def list_strategies(request: Request, db: Db) -> list[StrategyOut]:
    return await strategies.list_strategies(request, db)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_strategy(body: StrategyIn, request: Request, db: Db) -> StrategyOut:
    return await strategies.create_strategy(body, request, db)


@router.post("/check")
async def check_code(body: CheckIn) -> dict[str, Any]:
    return await strategies.check_code(body)


@router.get("/services")
async def services(request: Request) -> dict[str, Any]:
    return await strategies.services(request)


@router.get("/pnl")
async def all_pnl(
    db: Db,
    day: Annotated[date | None, Query(alias="date")] = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    return await strategies.all_pnl(db, day, account_id)


@router.get("/{strategy_id}/pnl")
async def strategy_pnl(
    strategy_id: int,
    db: Db,
    day: Annotated[date | None, Query(alias="date")] = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    return await strategies.strategy_pnl(strategy_id, db, day, account_id)


@router.get("/{strategy_id}")
async def read_strategy(
    strategy_id: int, request: Request, db: Db, timings: Annotated[int, Query(ge=0, le=120)] = 0
) -> StrategyDetail:
    return await strategies.read_strategy(strategy_id, request, db, timings)


@router.put("/{strategy_id}")
async def update_strategy(strategy_id: int, body: StrategyIn, request: Request, db: Db) -> StrategyDetail:
    return await strategies.update_strategy(strategy_id, body, request, db)


@router.delete("/{strategy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_strategy(strategy_id: int, request: Request, db: Db) -> Response:
    return await strategies.delete_strategy(strategy_id, request, db)


@router.post("/{strategy_id}/start", status_code=status.HTTP_202_ACCEPTED)
async def start_strategy(
    strategy_id: int, request: Request, db: Db, body: StartIn | None = None
) -> StrategyOut:
    return await strategies_runs.start_strategy(strategy_id, request, db, body)


@router.post("/{strategy_id}/stop", status_code=status.HTTP_202_ACCEPTED)
async def stop_strategy(
    strategy_id: int, request: Request, db: Db, body: StopIn | None = None
) -> StrategyOut:
    return await strategies_runs.stop_strategy(strategy_id, request, db, body)


@router.post("/{strategy_id}/restart", status_code=status.HTTP_202_ACCEPTED)
async def restart_strategy(
    strategy_id: int, request: Request, db: Db, body: StartIn | None = None
) -> StrategyOut:
    return await strategies_runs.restart_strategy(strategy_id, request, db, body)


@router.post("/{strategy_id}/squareoff")
async def squareoff_strategy(strategy_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.squareoff_strategy(strategy_id, request, db)


@router.get("/{strategy_id}/runs")
async def list_runs(strategy_id: int, db: Db) -> list[RunOut]:
    return await strategies.list_runs(strategy_id, db)


@router.get("/{strategy_id}/logs")
async def read_logs(
    strategy_id: int,
    db: Db,
    after_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    before_id: int | None = None,
) -> dict[str, Any]:
    return await strategies.read_logs(strategy_id, db, after_id, limit, before_id)


@router.get("/{strategy_id}/state")
async def read_strategy_state(strategy_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_read.read_strategy_state(strategy_id, request, db)


@legs_router.get("")
async def list_legs(
    request: Request,
    db: Db,
    strategy_id: str | None = None,
    status_: Annotated[Literal["open", "closed", "all"], Query(alias="status")] = "all",
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: int = Query(500, ge=1, le=2000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await strategies_legs.list_legs(request, db, strategy_id, status_, day, limit, offset)


@legs_router.get("/{uid}")
async def read_leg(uid: str, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.read_leg(uid, request, db)


@legs_router.post("/{uid}/exit")
async def exit_leg(uid: str, request: Request, db: Db, body: ExitIn | None = None) -> dict[str, Any]:
    return await strategies_legs.exit_leg(uid, request, db, body)


@legs_router.post("/{uid}/partial-exit")
async def partial_exit_leg(uid: str, body: PartialExitIn, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.partial_exit_leg(uid, body, request, db)


@legs_router.post("/{uid}/modify")
async def modify_leg(uid: str, body: ModifyIn, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.modify_leg(uid, body, request, db)


@legs_router.post("/{uid}/risk")
async def set_leg_risk(uid: str, body: RiskIn, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.set_leg_risk(uid, body, request, db)


@legs_router.post("/{uid}/reenter")
async def reenter_leg(uid: str, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.reenter_leg(uid, request, db)


@legs_router.post("/{uid}/stop-reentry")
async def stop_leg_reentry(uid: str, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.stop_leg_reentry(uid, request, db)


@legs_router.post("/{uid}/accounts/{account_id}/exit")
async def exit_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.exit_leg_account(uid, account_id, request, db)


@legs_router.post("/{uid}/accounts/{account_id}/stop")
async def stop_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.stop_leg_account(uid, account_id, request, db)


@legs_router.post("/{uid}/accounts/{account_id}/retry")
async def retry_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await strategies_legs.retry_leg_account(uid, account_id, request, db)


@legs_router.post("/{uid}/accounts/{account_id}/flat")
async def flat_leg_account(
    uid: str, account_id: int, request: Request, db: Db, body: FlatIn | None = None
) -> dict[str, Any]:
    return await strategies_legs.flat_leg_account(uid, account_id, request, db, body)
