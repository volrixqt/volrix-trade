from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.book import MaxAge, OrderBookOut, PositionsOut
from ..schemas.envelope import Envelope
from ..services.access.auth import current_user
from ..services.trading import book

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/orderbook", response_model=Envelope[list[OrderBookOut]])
async def all_order_books(request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return await book.all_order_books(request, db, max_age_ms)


@router.get("/positions", response_model=Envelope[list[PositionsOut]])
async def all_positions(request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return await book.all_positions(request, db, max_age_ms)


@router.get("/accounts/{account_id}/orderbook", response_model=Envelope[OrderBookOut])
async def account_order_book(account_id: int, request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return await book.account_order_book(account_id, request, db, max_age_ms)


@router.get("/accounts/{account_id}/positions", response_model=Envelope[PositionsOut])
async def account_positions(account_id: int, request: Request, db: Db, max_age_ms: int = MaxAge) -> Envelope:
    return await book.account_positions(account_id, request, db, max_age_ms)
