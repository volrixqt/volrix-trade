from __future__ import annotations

from fastapi import APIRouter, Query

from ..database.session import Db
from ..schemas.instrument_discovery import (
    ChainOut,
    DaysOut,
    ExpiriesOut,
    FormatsOut,
    FoundOut,
    FuturesOut,
    UnderlyingsOut,
)
from ..services.instruments import instrument_discovery
from ..services.instruments.instrument_discovery import (
    Day,
    DerivativeSegment,
    UnderlyingSegment,
)

router = APIRouter()


@router.get("/days")
async def instrument_days() -> DaysOut:
    return await instrument_discovery.instrument_days()


@router.get("/underlyings")
async def list_underlyings(
    segment: UnderlyingSegment = None,
    q: str | None = Query(None, max_length=40),
    limit: int = Query(500, ge=1, le=25000),
    day: Day = None,
) -> UnderlyingsOut:
    return await instrument_discovery.list_underlyings(segment, q, limit, day)


@router.get("/expiries")
async def list_expiries(
    underlying: str = Query(..., max_length=40),
    segment: DerivativeSegment = None,
    type: str | None = Query(None, description="OPT or FUT; both when omitted"),
    day: Day = None,
) -> ExpiriesOut:
    return await instrument_discovery.list_expiries(underlying, segment, type, day)


@router.get("/chain")
async def option_chain(
    db: Db,
    underlying: str = Query(..., max_length=40),
    expiry: str = Query("nearest", description="nearest, next, monthly, next_monthly or YYYY-MM-DD"),
    segment: DerivativeSegment = None,
    brokers: str | None = Query(
        None, description="Comma-separated, or all; default the brokers with an account"
    ),
    day: Day = None,
) -> ChainOut:
    return await instrument_discovery.option_chain(db, underlying, expiry, segment, brokers, day)


@router.get("/futures")
async def list_futures(
    underlying: str = Query(..., max_length=40),
    segment: DerivativeSegment = None,
    day: Day = None,
) -> FuturesOut:
    return await instrument_discovery.list_futures(underlying, segment, day)


@router.get("/resolve")
async def resolve_instrument(
    underlying: str | None = Query(None, max_length=40),
    symbol: str | None = Query(None, max_length=60, description="A cash or index symbol, e.g. RELIANCE"),
    segment: DerivativeSegment = None,
    expiry: str = Query("nearest", description="nearest, next, monthly, next_monthly or YYYY-MM-DD"),
    type: str | None = Query(None, description="CE, PE or FUT (with underlying)"),
    strike: str | None = Query(None, max_length=20),
    day: Day = None,
) -> FoundOut:
    return await instrument_discovery.resolve_instrument(underlying, symbol, segment, expiry, type, strike, day)


@router.get("/by-token")
async def instrument_by_token(
    segment: str,
    token: str = Query(..., max_length=20),
    day: Day = None,
) -> FoundOut:
    return await instrument_discovery.instrument_by_token(segment, token, day)


@router.get("/by-broker-symbol")
async def instrument_by_broker_symbol(
    broker: str,
    symbol: str | None = Query(None, max_length=80),
    token: str | None = Query(None, max_length=30),
    segment: str | None = None,
    day: Day = None,
) -> FoundOut:
    return await instrument_discovery.instrument_by_broker_symbol(broker, symbol, token, segment, day)


@router.get("/formats")
async def symbol_formats(day: Day = None) -> FormatsOut:
    return await instrument_discovery.symbol_formats(day)
