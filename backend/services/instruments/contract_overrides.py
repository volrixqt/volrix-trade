from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException, Request, status

from core.catalog.instrument_catalog import Invalid, NoInstruments, NotFound
from core.messaging.messaging import INSTRUMENTS_UPDATED

from ...config.settings import settings
from ...database import contract_overrides as queries
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import ContractOverride
from ...schemas.contract_overrides import ContractOverrideIn, ContractOverrideOut, ContractOverridesOut
from ..updates import post_update
from .instrument_discovery import catalogs
from .refresh import Refresher, apply_overrides, load_overrides, today_ist

log = logging.getLogger("volrix.instruments")

KIND_LABELS = {"OPT": "options", "FUT": "futures", None: "options and futures"}


def override_out(row: ContractOverride) -> ContractOverrideOut:
    return ContractOverrideOut(
        id=row.id,
        segment=row.segment,
        underlying=row.underlying,
        kind=row.kind,
        expiry=row.expiry,
        onward=row.onward,
        lot_size=row.lot_size,
        max_order_qty=row.max_order_qty,
        note=row.note,
        active=row.onward or row.expiry >= today_ist(),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def describe(row: ContractOverride) -> str:
    when = f"{row.expiry:%d %b %Y}" + (" and later expiries" if row.onward else "")
    parts = []
    if row.lot_size is not None:
        parts.append(f"lot size {row.lot_size:,}")
    if row.max_order_qty is not None:
        parts.append(f"largest order {row.max_order_qty:,}")
    return f"{row.underlying} {KIND_LABELS[row.kind]} {when}: {', '.join(parts)}"


async def list_contract_overrides(db: Db) -> ContractOverridesOut:
    rows = list(await queries.all_overrides(db))
    return ContractOverridesOut(date=today_ist(), overrides=[override_out(row) for row in rows])


def _check(body: ContractOverrideIn) -> str:
    try:
        catalog = catalogs.get()
    except NoInstruments as exc:
        raise FieldErrors({"underlying": str(exc)}) from None
    try:
        item = catalog.underlying(body.underlying, body.segment)
    except (NotFound, Invalid) as exc:
        raise FieldErrors({"underlying": str(exc)}) from None
    infos = item.expiries.get(body.kind) if body.kind else catalog.expiries(item.name, body.segment)
    if not infos:
        raise FieldErrors({"kind": f"{item.name} has no {KIND_LABELS[body.kind]} in {body.segment}."})
    listed = {info.expiry: info for info in infos}
    info = listed.get(body.expiry)
    if info is None and not body.onward:
        shown = ", ".join(f"{day:%d %b %Y}" for day in sorted(listed)[:6])
        raise FieldErrors(
            {"expiry": f"{item.name} has no {KIND_LABELS[body.kind]} expiring on {body.expiry:%d %b %Y}. "
             f"Listed: {shown}."}
        )
    lot = body.lot_size or (info.lot_size if info is not None else None)
    if body.max_order_qty is not None and lot and body.max_order_qty < lot:
        raise FieldErrors({"max_order_qty": f"The largest order must be at least one lot ({lot:,})."})
    return item.name


def _same(row: ContractOverride, body: ContractOverrideIn, name: str) -> bool:
    return (row.segment, row.underlying, row.kind, row.expiry, row.onward) == (
        body.segment,
        name,
        body.kind,
        body.expiry,
        body.onward,
    )


async def _publish(request: Request, db) -> None:
    runner: Refresher = request.app.state.instruments
    await runner.wait_idle()
    overrides = await load_overrides(db)
    changed = await asyncio.to_thread(apply_overrides, settings.data_dir, overrides)
    if changed is None:
        return
    log.info("Applied %d contract overrides: %d contracts differ from the contract files", len(overrides), changed)
    if runner.publish is not None:
        await runner.publish(INSTRUMENTS_UPDATED, {"date": today_ist().isoformat(), "sources": ["overrides"]})
    runner.warm()


async def _save(row: ContractOverride, body: ContractOverrideIn, db, verb: str) -> None:
    name = await asyncio.to_thread(_check, body)
    for other in await queries.all_overrides(db):
        if other.id != row.id and _same(other, body, name):
            raise FieldErrors({"expiry": "There's already an override for this; change that one instead."})
    row.segment, row.underlying, row.kind = body.segment, name, body.kind
    row.expiry, row.onward = body.expiry, body.onward
    row.lot_size, row.max_order_qty, row.note = body.lot_size, body.max_order_qty, body.note
    row.updated_at = utcnow()
    if row.id is None:
        row.created_at = row.updated_at
        queries.add_override(db, row)
    await db.flush()
    await post_update(
        db,
        level="warning",
        category="instruments",
        title=f"Contract override {verb}",
        message=describe(row) + (f" ({row.note})" if row.note else ""),
    )
    await db.commit()


async def create_contract_override(body: ContractOverrideIn, request: Request, db: Db) -> ContractOverrideOut:
    row = ContractOverride()
    await _save(row, body, db, "added")
    await _publish(request, db)
    return override_out(row)


async def update_contract_override(
    override_id: int, body: ContractOverrideIn, request: Request, db: Db
) -> ContractOverrideOut:
    row = await queries.override_by_id(db, override_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such override.")
    await _save(row, body, db, "changed")
    await _publish(request, db)
    return override_out(row)


async def delete_contract_override(override_id: int, request: Request, db: Db) -> None:
    row = await queries.override_by_id(db, override_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such override.")
    text = describe(row)
    await queries.remove_override(db, row)
    await post_update(db, level="warning", category="instruments", title="Contract override removed", message=text)
    await db.commit()
    await _publish(request, db)
