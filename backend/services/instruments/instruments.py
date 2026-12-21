from __future__ import annotations

import asyncio
from datetime import date

from fastapi import HTTPException, Query, Request, status

from core.catalog import delta_products
from core.catalog.instruments import ALL_SEGMENTS, PRIMARY, current_dir

from ...config.settings import settings
from ...database import instruments as queries
from ...database.session import Db
from ...exceptions.errors import FieldErrors
from ...schemas.instruments import InstrumentOut, RefreshIn, SearchOut, SourceStatusOut, StatusOut
from . import delta, query
from .refresh import SOURCE_NAMES, AlreadyRunning, Refresher, account_brokers, today_ist


def refresher(request: Request) -> Refresher:
    return request.app.state.instruments


async def build_status(request: Request, db) -> StatusOut:
    runner = refresher(request)
    today = today_ist()
    brokers = set(await account_brokers(db))
    rows = {row.source: row for row in await queries.instrument_sources(db)}
    folder = current_dir(settings.data_dir)
    shown = [s for s in SOURCE_NAMES if s == PRIMARY or s in brokers or s in rows]
    sources = []
    for source in shown:
        row = rows.get(source)
        sources.append(
            SourceStatusOut(
                source=source,
                name=SOURCE_NAMES[source],
                role="primary" if source == PRIMARY else "broker",
                has_account=source in brokers,
                up_to_date=bool(row and row.files_date == today and row.last_success_at),
                files_date=row.files_date if row else None,
                last_success_at=row.last_success_at if row else None,
                last_attempt_at=row.last_attempt_at if row else None,
                row_count=row.row_count if row else None,
                source_rows=row.source_rows if row else None,
                raw_bytes=row.raw_bytes if row else None,
                gzip_bytes=row.gzip_bytes if row else None,
                parquet_bytes=row.parquet_bytes if row else None,
                new_count=row.new_count if row else None,
                expired_count=row.expired_count if row else None,
                renamed_count=row.renamed_count if row else None,
                mismatch_count=row.mismatch_count if row else None,
                duration_ms=row.duration_ms if row else None,
                last_error=row.last_error if row else None,
                last_error_at=row.last_error_at if row else None,
            )
        )
    primary = rows.get(PRIMARY)
    return StatusOut(
        running=runner.running,
        running_since=runner.started_at if runner.running else None,
        running_sources=runner.sources if runner.running else [],
        today=today,
        current_date=date.fromisoformat(folder.name) if folder else None,
        instrument_count=primary.row_count if primary and folder else None,
        sources=sources,
    )


async def instrument_status(request: Request, db: Db) -> StatusOut:
    return await build_status(request, db)


async def refresh_instruments(request: Request, db: Db, body: RefreshIn | None = None) -> StatusOut:
    broker = body.broker if body else None
    if broker is not None:
        if broker not in SOURCE_NAMES:
            raise FieldErrors({"broker": "Choose one of the supported brokers."})
        if broker != PRIMARY and broker not in await account_brokers(db):
            raise FieldErrors({"broker": f"Add a {SOURCE_NAMES[broker]} account first."})
    runner = refresher(request)
    try:
        runner.start(await runner.plan(only=broker, db=db))
    except AlreadyRunning:
        raise HTTPException(status.HTTP_409_CONFLICT, "An instrument update is already running.") from None
    return await build_status(request, db)


def _current():
    folder = current_dir(settings.data_dir)
    if folder is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Instrument lists haven't been downloaded yet. Use Update instruments on the Brokers page.",
        )
    return folder


async def search_instruments(
    q: str = Query("", max_length=80),
    segment: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> SearchOut:
    segments = [*ALL_SEGMENTS, delta_products.SEGMENT]
    if segment and segment not in segments:
        raise FieldErrors({"segment": f"Use one of {', '.join(segments)}."})
    only_delta = segment == delta_products.SEGMENT
    products = delta.current() if not segment or only_delta else None
    folder = None if only_delta else current_dir(settings.data_dir)
    if folder is None and products is None:
        if only_delta:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Delta Exchange's product list hasn't been downloaded yet. Update instruments on the Brokers page.",
            )
        folder = _current()
    day = date.fromisoformat(folder.name) if folder is not None else products.day
    if not q.strip():
        return SearchOut(date=day, brokers=[], results=[], truncated=False)
    brokers, rows, truncated = [], [], False
    if folder is not None:
        brokers, rows, truncated = await asyncio.to_thread(query.search, folder, q, segment or None, limit)
    results = [InstrumentOut(**row) for row in rows]
    if products is not None and len(results) < limit:
        found, more = products.search(q, limit - len(results))
        results += [delta.out(product) for product in found]
        truncated = truncated or more
        if found:
            brokers = [*brokers, delta_products.BROKER]
    elif products is not None and products.search(q, 1)[0]:
        truncated = True
    return SearchOut(date=day, brokers=brokers, results=results, truncated=truncated)


async def read_instrument(key: str) -> InstrumentOut:
    if delta_products.is_delta_key(key.strip()):
        products = delta.current()
        product = products.get(key.strip().upper()) if products is not None else None
        if product is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"No Delta Exchange product {key} in the current list."
            )
        return delta.out(product)
    folder = _current()
    row = await asyncio.to_thread(query.get, folder, key.strip().upper())
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No instrument {key} in today's list.")
    return InstrumentOut(**row)
