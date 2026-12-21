from __future__ import annotations

import asyncio

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core.catalog.instrument_catalog import Catalog
from core.streams.resolve import cash_key

from ...database import streams as queries
from ...database.session import Db, utcnow
from ...database.streams import stored_selections
from ...exceptions.errors import FieldErrors
from ...models import StreamUniverse
from ...nats.streams import streams_changed
from ...schemas.streams import (
    CustomIn,
    CustomPatch,
    UniverseDetail,
    UniverseMember,
    UniverseOut,
    UniversesOut,
)
from .streams import _catalog
from .universes import BUILT_IN, CUSTOM, CUSTOM_KEY, INSTRUMENT_KEY, new_custom_key


def _mapped(catalog: Catalog | None, row: StreamUniverse) -> int | None:
    if catalog is None:
        return None
    if row.kind == CUSTOM:
        return len(catalog.get_many(row.symbols or []))
    return sum(1 for s in row.symbols or [] if cash_key(catalog, s))


def _universe_out(row: StreamUniverse, catalog: Catalog | None) -> UniverseOut:
    return UniverseOut(
        key=row.key,
        name=row.name,
        kind=row.kind,
        source=row.source,
        count=len(row.symbols or []),
        mapped=_mapped(catalog, row),
        fetched_at=row.fetched_at,
        last_attempt_at=row.last_attempt_at,
        last_error=row.last_error,
    )


def _sort_key(row: StreamUniverse) -> tuple:
    order = list(BUILT_IN)
    return (row.kind == CUSTOM, order.index(row.key) if row.key in order else 0, row.name.lower())


async def _universes(request: Request, db: AsyncSession) -> UniversesOut:
    rows = sorted(await queries.universes(db), key=_sort_key)
    catalog = await _catalog()
    items = await asyncio.to_thread(lambda: [_universe_out(row, catalog) for row in rows])
    return UniversesOut(running=request.app.state.universes.running, items=items)


async def list_universes(request: Request, db: Db) -> UniversesOut:
    return await _universes(request, db)


async def refresh_universes(request: Request, db: Db) -> UniversesOut:
    universes = request.app.state.universes
    if universes.running:
        raise HTTPException(status.HTTP_409_CONFLICT, "The stock lists are already being refreshed.")
    await db.commit()
    await universes.refresh(reason="manual")
    return await _universes(request, db)


async def read_universe(key: str, db: Db) -> UniverseDetail:
    row = await queries.universe_by_key(db, key)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This stock list doesn't exist.")
    catalog = await _catalog()

    def members() -> list[UniverseMember]:
        out = []
        if row.kind == CUSTOM:
            found = catalog.get_many(row.symbols or []) if catalog else {}
            for key in row.symbols or []:
                item = found.get(key)
                out.append(
                    UniverseMember(
                        symbol=item.name if item else key, key=key, name=item.display_name if item else None
                    )
                )
            return out
        for symbol in row.symbols or []:
            mapped = cash_key(catalog, symbol) if catalog else None
            out.append(UniverseMember(symbol=symbol, key=mapped, name=None))
        return out

    base = _universe_out(row, catalog)
    return UniverseDetail(**base.model_dump(), members=await asyncio.to_thread(members))


async def _clean_custom(db: AsyncSession, name: str | None, keys: list[str] | None, key: str | None = None):
    errors = {}
    clean_name = None
    if name is not None:
        clean_name = " ".join(name.split())
        if not clean_name:
            errors["name"] = "Enter a name for this list."
        else:
            taken = await queries.universe_key_named(db, clean_name)
            if taken is not None and taken != key:
                errors["name"] = "You already have a stock list with this name."
    clean_keys = None
    if keys is not None:
        clean_keys = list(dict.fromkeys(k.strip().upper() for k in keys if k.strip()))
        bad = [k for k in clean_keys if not INSTRUMENT_KEY.fullmatch(k)]
        if bad:
            errors["keys"] = f"Use NSE cash instruments (NSE_EQ:<token>): {', '.join(bad[:5])}."
        elif not clean_keys:
            errors["keys"] = "Add at least one stock."
        else:
            catalog = await _catalog()
            if catalog is not None:
                found = await asyncio.to_thread(catalog.get_many, clean_keys)
                missing = [k for k in clean_keys if k not in found]
                if missing:
                    errors["keys"] = f"Not in today's NSE list: {', '.join(missing[:5])}."
    if errors:
        raise FieldErrors(errors)
    return clean_name, clean_keys


async def create_universe(body: CustomIn, request: Request, db: Db) -> UniverseOut:
    name, keys = await _clean_custom(db, body.name, body.keys)
    now = utcnow()
    row = StreamUniverse(
        key=new_custom_key(),
        name=name,
        kind=CUSTOM,
        source="custom",
        symbols=keys,
        fetched_at=now,
        created_at=now,
        updated_at=now,
    )
    queries.add_universe(db, row)
    await db.commit()
    await streams_changed(request)
    return _universe_out(row, await _catalog())


async def _custom(db: AsyncSession, key: str) -> StreamUniverse:
    row = await queries.universe_by_key(db, key)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This stock list doesn't exist.")
    if row.kind != CUSTOM or not CUSTOM_KEY.fullmatch(row.key):
        raise HTTPException(status.HTTP_409_CONFLICT, "Built-in stock lists can't be changed.")
    return row


async def update_universe(key: str, body: CustomPatch, request: Request, db: Db) -> UniverseOut:
    row = await _custom(db, key)
    name, keys = await _clean_custom(db, body.name, body.keys, key)
    if name is not None:
        row.name = name
    if keys is not None:
        row.symbols = keys
    row.updated_at = row.fetched_at = utcnow()
    await db.commit()
    await streams_changed(request)
    return _universe_out(row, await _catalog())


async def delete_universe(key: str, request: Request, db: Db) -> None:
    row = await _custom(db, key)
    users = [r.name for r, _ in await stored_selections(db) if key in (r.universes or [])]
    if users:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"This list is used by {', '.join(users)}. Remove it there first."
        )
    await queries.delete_universe_row(db, row)
    await db.commit()
    await streams_changed(request)
