from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Literal

from fastapi import HTTPException, Query, Request, Response, status

from brokers.shared.history import HISTORY
from core.marketdata.daily import parse_day, segments_of
from core.marketdata.history import KINDS, SERIES_RANKS, parse_moment
from core.marketdata.ticks import split_key
from core.marketdata.wanted import SERIES_SEGMENTS
from core.messaging.messaging import HISTORY_CONTROL, HISTORY_DELETE, HISTORY_STATUS, HISTORY_UPDATED
from core.scheduling.market_calendar import DELTA_FO, NSE_FO
from core.streams import COMMODITY_UNDERLYINGS, INDEX_UNDERLYINGS, always_on_instruments

from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...nats.history import _ask
from ...schemas.history import ControlIn
from ..accounts.usage import plural, quoted
from ..instruments.instrument_discovery import catalogs
from ..updates import post_update
from . import reads
from .guard import running_needs
from .inputs import sources
from .service import last_status

log = logging.getLogger("volrix.history.api")

DEFAULT_LIMIT = 1000
MAX_LIMIT = 100_000
DAILY_LIMIT = 10_000
STATUS_WAIT = 1.5
SUMMARY_WAIT = 10.0
DELETE_WAIT = 120.0
DELTA_UNDERLYINGS = ("BTC", "ETH")
SEGMENTS = ("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO")
EMPTY_STORE = {
    "instruments": 0,
    "rows": 0,
    "size_bytes": 0,
    "kinds": [{"kind": k, "wanted": 0, "stored": 0, "rows": 0, "first": None, "last": None} for k in KINDS],
    "unwanted": 0,
    "continuous": 0,
    "daily": {"wanted": 0, "stored": 0, "rows": 0, "first": None, "last": None},
    "greeks": {"rows": 0, "days": 0, "pending": 0, "straddles": 0},
}
EMPTY_JOBS = {"running": [], "recent": [], "today": {}}


def _always_on() -> list[dict[str, str]]:
    try:
        catalog = catalogs.get()
    except Exception:
        return []
    return [{"key": i.key, "symbol": i.display_name or i.symbol} for i in always_on_instruments(catalog)]


async def _summary(request: Request) -> dict[str, Any]:
    found = await reads.quietly(request.app, "summary", {}, SUMMARY_WAIT)
    if found is None:
        return {
            "store": EMPTY_STORE,
            "through": dict.fromkeys(SEGMENTS),
            "waiting": dict.fromkeys(SEGMENTS, 0),
            "jobs": EMPTY_JOBS,
        }
    return found


async def history_status(request: Request, db: Db) -> dict[str, Any]:
    service, summary = await asyncio.gather(_ask(request, HISTORY_STATUS, {}, STATUS_WAIT), _summary(request))
    order, settings = await sources(db)
    await db.commit()
    saved = await last_status()
    reachable = bool(service and service.get("ok"))
    return {
        "reachable": reachable,
        "service": service if reachable else None,
        "enabled": settings.history,
        "store": summary["store"],
        "through": summary["through"],
        "waiting": summary["waiting"],
        "last_run": saved.get("last"),
        "jobs": summary["jobs"],
        "backfills": [b for b in saved.get("backfills") or [] if isinstance(b, dict)][:10],
        "sources": [
            {
                "account_id": s.id,
                "label": s.label,
                "broker": s.broker,
                "logged_in": s.logged_in,
                "oi": bool(HISTORY[s.broker].oi) if s.broker in HISTORY else False,
                "max_days": HISTORY[s.broker].max_days if s.broker in HISTORY else 0,
                "verified": bool(HISTORY[s.broker].verified) if s.broker in HISTORY else False,
            }
            for s in order
        ],
        "brokers": sorted(HISTORY),
        "always_on": await asyncio.to_thread(_always_on),
    }


async def history_control(body: ControlIn, request: Request) -> dict[str, Any]:
    data = await _ask(request, HISTORY_CONTROL, {"action": body.action}, 5)
    if not data:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The history service isn't running.")
    if not data.get("ok"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, data.get("error") or "The history service refused.")
    return {"reachable": True, "service": data}


async def history_instruments(
    request: Request,
    kind: str | None = Query(None, max_length=20),
    q: str = Query("", max_length=80),
    wanted: bool | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> Response:
    if kind and kind not in KINDS:
        raise FieldErrors({"kind": f"Use one of {', '.join(KINDS)}."})
    args = {"kind": kind or None, "q": q, "wanted": wanted, "limit": limit, "offset": offset}
    return await reads.response(request.app, "instruments", args)


def _instrument_key(key: str) -> str:
    key = key.strip().upper()
    try:
        split_key(key)
    except ValueError:
        raise FieldErrors({"key": "Use an instrument key like NSE_EQ:10576."}) from None
    return key


async def _delete(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    messaging = getattr(request.app.state, "messaging", None)
    found = await messaging.request(HISTORY_DELETE, payload, wait=DELETE_WAIT) if messaging else None
    if not found:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reads.UNREACHABLE)
    if not found.get("ok"):
        code = found.get("status")
        raise HTTPException(
            code if isinstance(code, int) and 400 <= code < 600 else status.HTTP_503_SERVICE_UNAVAILABLE,
            str(found.get("error") or reads.UNREACHABLE),
        )
    return found


async def delete_history(
    request: Request,
    db: Db,
    scope: Literal["unwanted"] | None = None,
    key: str | None = Query(None, max_length=40),
) -> dict[str, Any]:
    if (scope is None) == (key is None):
        raise FieldErrors({"scope": "Give scope=unwanted or one key."})
    needs = await running_needs(db)
    if key is not None:
        key = _instrument_key(key)
        users = needs.get(key)
        if users:
            one = len(users) == 1
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{quoted(users)} {'is' if one else 'are'} running and {'needs' if one else 'need'} {key}. "
                f"Stop {'it' if one else 'them'} before deleting this instrument's stored history.",
            )
        found = await _delete(request, {"keys": [key]})
        title = f"Stored history of {key} deleted"
    else:
        found = await _delete(request, {"keep": sorted(needs)})
        title = "Stored history that is no longer selected deleted"
    instruments, rows, kept = (
        int(found.get("instruments") or 0),
        int(found.get("rows") or 0),
        int(found.get("kept") or 0),
    )
    if instruments or kept:
        message = f"{instruments:,} instruments, {rows:,} candles"
        if kept:
            message += f"; kept {plural(kept, 'instrument')} that running strategies need"
        await post_update(db, level="info", category="history", title=title, message=message)
        await db.commit()
        await request.app.state.messaging.publish(
            HISTORY_UPDATED, {"deleted": instruments, "at": utcnow().isoformat(timespec="seconds")}
        )
    if scope is not None:
        return {"instruments": instruments, "rows": rows, "kept": kept}
    return {"instruments": instruments, "rows": rows}


def _moment(value: str | None, name: str, end: bool) -> int | None:
    try:
        return parse_moment(value, end)
    except ValueError as exc:
        raise FieldErrors({name: str(exc)}) from None


def _range(start: str | None, end: str | None) -> tuple[int | None, int | None]:
    low, high = _moment(start, "start", False), _moment(end, "end", True)
    if low is not None and high is not None and low > high:
        raise FieldErrors({"start": "The start must not be after the end."})
    return low, high


def candles_args(key: str, start: str | None, end: str | None, limit: int) -> dict[str, Any]:
    low, high = _range(start, end)
    return {"key": _instrument_key(key), "low": low, "high": high, "limit": limit}


async def candles(
    request: Request,
    key: str = Query(..., max_length=40),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> Response:
    return await reads.response(request.app, "candles", candles_args(key, start, end, limit))


async def candles_data(
    request: Request, key: str, start: str | None, end: str | None, limit: int
) -> dict[str, Any]:
    return await reads.data(request.app, "candles", candles_args(key, start, end, limit))


async def daily_candles(
    request: Request,
    underlying: str | None = Query(None, max_length=40),
    key: str | None = Query(None, max_length=40),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=DAILY_LIMIT),
) -> Response:
    name = (underlying or "").strip().upper() or None
    key = _instrument_key(key) if key and key.strip() else None
    if name is None and key is None:
        raise FieldErrors({"underlying": "Give an underlying like NIFTY or RELIANCE, or a key."})
    try:
        segments_of(segment)
        low, high = parse_day(start, "start"), parse_day(end, "end")
    except ValueError as exc:
        field, _, text = str(exc).partition(": ")
        raise FieldErrors({field: text[:1].upper() + text[1:]}) from None
    if low is not None and high is not None and low > high:
        raise FieldErrors({"start": "The start must not be after the end."})
    args = {
        "key": key,
        "underlying": name,
        "segment": segment,
        "start": low.isoformat() if low else None,
        "end": high.isoformat() if high else None,
        "limit": limit,
    }
    return await reads.response(request.app, "daily", args)


async def continuous_series(request: Request) -> Response:
    return await reads.response(request.app, "series", {})


def _series_segment(name: str, segment: str | None) -> str:
    if segment is None or not segment.strip():
        return INDEX_UNDERLYINGS.get(name) or COMMODITY_UNDERLYINGS.get(name) or NSE_FO
    segment = segment.strip().upper()
    if segment not in SERIES_SEGMENTS:
        raise FieldErrors({"segment": f"Use one of {', '.join(SERIES_SEGMENTS)}."})
    return segment


def continuous_args(
    underlying: str, rank: int, segment: str | None, start: str | None, end: str | None, limit: int
) -> dict[str, Any]:
    name = underlying.strip().upper()
    if not name:
        raise FieldErrors({"underlying": "Give an underlying like NIFTY."})
    if not 1 <= rank <= SERIES_RANKS:
        raise FieldErrors({"rank": "Use 1, 2 or 3."})
    segment = _series_segment(name, segment)
    low, high = _range(start, end)
    return {"underlying": name, "rank": rank, "segment": segment, "low": low, "high": high, "limit": limit}


async def continuous_candles(
    request: Request,
    underlying: str = Query(..., max_length=40),
    rank: int = Query(1),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> Response:
    args = continuous_args(underlying, rank, segment, start, end, limit)
    return await reads.response(request.app, "continuous", args)


async def continuous_data(
    request: Request,
    underlying: str,
    rank: int,
    segment: str | None,
    start: str | None,
    end: str | None,
    limit: int,
) -> dict[str, Any]:
    args = continuous_args(underlying, rank, segment, start, end, limit)
    return await reads.data(request.app, "continuous", args)


def _option_segment(name: str, segment: str | None) -> str:
    if segment is not None and segment.strip().upper() == DELTA_FO:
        return DELTA_FO
    if (segment is None or not segment.strip()) and name in DELTA_UNDERLYINGS:
        return DELTA_FO
    return _series_segment(name, segment)


def _expiry(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise FieldErrors({"expiry": "Use a date like 2026-11-27."}) from None


async def straddle_candles(
    request: Request,
    underlying: str = Query(..., max_length=40),
    expiry: str | None = Query(None, max_length=20),
    segment: str | None = Query(None, max_length=20),
    start: str | None = Query(None, max_length=20),
    end: str | None = Query(None, max_length=20),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
) -> Response:
    name = underlying.strip().upper()
    if not name:
        raise FieldErrors({"underlying": "Give an underlying like NIFTY."})
    segment = _option_segment(name, segment)
    wanted = _expiry(expiry)
    low, high = _range(start, end)
    args = {
        "underlying": name,
        "segment": segment,
        "expiry": wanted.isoformat() if wanted else None,
        "low": low,
        "high": high,
        "limit": limit,
    }
    return await reads.response(request.app, "straddles", args)
