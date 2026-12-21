from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, Query, Request, status

from core.marketdata import store
from core.marketdata.ticks import split_key
from core.messaging.messaging import GREEKS_STATUS, STREAM_CONTROL, STREAM_INSTRUMENTS, STREAM_STATUS
from core.scheduling.market_calendar import IST

from ...database import stream_live as queries
from ...database.session import Db
from ...exceptions.errors import FieldErrors
from ...nats.stream_live import _ask
from ...schemas.stream_live import ControlIn
from ..history import backfill as history_backfills


async def live_status(request: Request, db: Db) -> dict[str, Any]:
    backfills = await history_backfills.recent(db)
    data, greeks = await asyncio.gather(
        _ask(request, STREAM_STATUS, {}, 1.5), _ask(request, GREEKS_STATUS, {}, 1.5)
    )
    today = datetime.now(IST).date().isoformat()
    if data and data.get("ok"):
        await _name_accounts(db, data)
    return {
        "reachable": bool(data and data.get("ok")),
        "status": data if data and data.get("ok") else None,
        "greeks": greeks if greeks and greeks.get("ok") else None,
        "backfills": [b for b in backfills if b.get("day") == today][:5],
    }


async def _name_accounts(db: Db, data: dict[str, Any]) -> None:
    connections = data.get("connections") or []
    wanted = {c.get("account_id") for c in connections if str(c.get("label") or "").startswith("#")}
    wanted.discard(None)
    if not wanted:
        return
    rows = await queries.account_labels(db, wanted)
    names = dict(rows.all())
    await db.commit()
    for connection in connections:
        name = names.get(connection.get("account_id"))
        if name and str(connection.get("label") or "").startswith("#"):
            connection["label"] = name


async def live_control(body: ControlIn, request: Request) -> dict[str, Any]:
    data = await _ask(request, STREAM_CONTROL, {"action": body.action}, 5)
    if not data:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The stream service isn't running.")
    if not data.get("ok"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, data.get("error") or "The stream service refused.")
    return {"reachable": True, "status": data}


async def live_instruments(request: Request, q: str = Query("", max_length=80)) -> dict[str, Any]:
    data = await _ask(request, STREAM_INSTRUMENTS, {"q": q, "limit": 30}, 2)
    if not data:
        return {"reachable": False, "running": False, "instruments": []}
    return {
        "reachable": True,
        "running": bool(data.get("running")),
        "instruments": data.get("instruments") or [],
    }


def _redis(request: Request):
    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Redis isn't configured.")
    return redis


def _instrument_key(key: str) -> str:
    key = key.strip().upper()
    try:
        split_key(key)
    except ValueError:
        raise FieldErrors({"key": "Use an instrument key like MCX_FO:584518."}) from None
    return key


def _redis_down(exc: Exception) -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, f"Redis isn't reachable ({type(exc).__name__})."
    )


async def live_candles(
    request: Request,
    key: str = Query(..., max_length=40),
    limit: int = Query(10, ge=1, le=1440),
    day: date | None = None,
) -> dict[str, Any]:
    key = _instrument_key(key)
    redis = _redis(request)
    day = day or datetime.now(IST).date()
    try:
        closed = await store.closed(redis, key, day, limit)
        greeks = (
            await store.greeks(redis, key, day, closed[-1].minute, closed[0].minute, len(closed))
            if closed
            else []
        )
    except Exception as exc:
        raise _redis_down(exc) from None
    by_minute = {row.minute: row.to_dict() for row in greeks}
    return {
        "key": key,
        "day": day.isoformat(),
        "closed": [{**c.to_dict(), "greeks": by_minute.get(c.minute)} for c in closed],
    }


async def live_greeks(
    request: Request,
    key: str = Query(..., max_length=40),
    start: int | None = Query(None, ge=0),
    end: int | None = Query(None, ge=0),
    limit: int = Query(375, ge=1, le=1500),
    day: date | None = None,
) -> dict[str, Any]:
    key = _instrument_key(key)
    if start is not None and end is not None and start > end:
        raise FieldErrors({"start": "The start minute must not be after the end minute."})
    redis = _redis(request)
    if day is None:
        moment = end if end is not None else start
        day = store.candle_day(moment) if moment is not None else datetime.now(IST).date()
    try:
        rows = await store.greeks(redis, key, day, start, end, limit)
    except Exception as exc:
        raise _redis_down(exc) from None
    return {"key": key, "day": day.isoformat(), "greeks": [row.to_dict() for row in rows]}
