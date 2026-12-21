from fastapi import APIRouter, Depends, Request, status

from ..database.session import Db
from ..schemas.envelope import Envelope
from ..schemas.test_orders import PreviewOut, TestOrderCreate, TestOrderOut
from ..services.access.auth import current_user
from ..services.trading import test_orders

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/accounts/{account_id}/test-order/preview")
async def preview(
    account_id: int, request: Request, db: Db, symbol: str | None = None
) -> Envelope[PreviewOut]:
    return await test_orders.preview(account_id, request, db, symbol)


@router.get("/accounts/{account_id}/test-orders")
async def list_test_orders(account_id: int, db: Db) -> Envelope[list[TestOrderOut]]:
    return await test_orders.list_test_orders(account_id, db)


@router.post("/accounts/{account_id}/test-orders", status_code=status.HTTP_201_CREATED)
async def place_test_order(
    account_id: int, body: TestOrderCreate, request: Request, db: Db
) -> Envelope[TestOrderOut]:
    return await test_orders.place_test_order(account_id, body, request, db)


@router.post("/test-orders/{order_id}/refresh")
async def refresh_test_order(order_id: int, request: Request, db: Db) -> Envelope[TestOrderOut]:
    return await test_orders.refresh_test_order(order_id, request, db)


@router.post("/test-orders/{order_id}/cancel")
async def cancel_test_order(order_id: int, request: Request, db: Db) -> Envelope[TestOrderOut]:
    return await test_orders.cancel_test_order(order_id, request, db)
