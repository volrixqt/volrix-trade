from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from ..database.session import Db
from ..schemas.envelope import Envelope
from ..schemas.orders import OrderCreate, OrderDetail, OrderModify, OrderOut
from ..services.access.auth import current_user
from ..services.trading import orders

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.post("/orders", status_code=status.HTTP_202_ACCEPTED)
async def place_order(body: OrderCreate, request: Request, db: Db) -> Envelope[OrderOut]:
    return await orders.place_order(body, request, db)


@router.get("/orders")
async def list_orders(
    db: Db,
    account_id: int | None = None,
    strategy_id: str | None = None,
    status_: Annotated[str | None, Query(alias="status")] = None,
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> Envelope[list[OrderOut]]:
    return await orders.list_orders(db, account_id, strategy_id, status_, day, limit, offset)


@router.get("/orders/{intent_id}")
async def read_order(intent_id: str, db: Db) -> Envelope[OrderDetail]:
    return await orders.read_order(intent_id, db)


@router.post("/orders/{intent_id}/not-placed", status_code=status.HTTP_202_ACCEPTED)
async def order_not_placed(intent_id: str, request: Request, db: Db) -> Envelope[OrderOut]:
    return await orders.order_not_placed(intent_id, request, db)


@router.post("/orders/{intent_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_order(intent_id: str, request: Request, db: Db) -> Envelope[OrderOut]:
    return await orders.cancel_order(intent_id, request, db)


@router.post("/orders/{intent_id}/modify", status_code=status.HTTP_202_ACCEPTED)
async def modify_order(intent_id: str, body: OrderModify, request: Request, db: Db) -> Envelope[OrderOut]:
    return await orders.modify_order(intent_id, body, request, db)
