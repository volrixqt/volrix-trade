from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from ..database.session import Db
from ..services.access.auth import current_user
from ..services.pnl import pnl
from ..services.pnl.pnl import MAX_DAYS, CountFrom, Mode, Scope

router = APIRouter(prefix="/api/pnl", dependencies=[Depends(current_user)])


@router.get("/series")
async def read_series(
    db: Db,
    scope: Scope = "all",
    mode: Mode = "live",
    currency: str = "INR",
    interval: str = "1m",
    strategy_id: int | None = None,
    account_id: int | None = None,
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
    days: Annotated[int | None, Query(ge=1, le=MAX_DAYS)] = None,
    run_id: str | None = None,
    count_from: CountFrom = "entry",
) -> dict[str, Any]:
    return await pnl.read_series(
        db, scope, mode, currency, interval, strategy_id, account_id, start, end, days, run_id, count_from
    )


@router.get("/scopes")
async def read_scopes(db: Db) -> dict[str, Any]:
    return await pnl.read_scopes(db)


@router.get("/today")
async def read_today(
    db: Db,
    mode: Mode = "live",
    currency: str = "INR",
    day: Annotated[date | None, Query(alias="date")] = None,
    count_from: CountFrom = "entry",
) -> dict[str, Any]:
    return await pnl.read_today(db, mode, currency, day, count_from)


@router.get("/price")
async def read_price(
    request: Request,
    key: str | None = Query(None, max_length=40),
    underlying: str | None = Query(None, max_length=40),
    segment: str | None = Query(None, max_length=20),
    interval: str = "1m",
    start: Annotated[str | None, Query(alias="from", max_length=10)] = None,
    end: Annotated[str | None, Query(alias="to", max_length=10)] = None,
) -> dict[str, Any]:
    return await pnl.read_price(request, key, underlying, segment, interval, start, end)
