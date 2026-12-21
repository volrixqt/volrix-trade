from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from brokers.shared.base import failure
from brokers.shared.capabilities import NO_STREAM, STREAMS
from core.catalog.instrument_catalog import Catalog, NoInstruments
from core.streams import (
    CASH_EQUITY,
    DELTA_CRYPTO,
    KIND_NAMES,
    STOCK_FO,
    ExpiryRule,
    Selection,
    SelectionInvalid,
    normalise,
    stock_fo_names,
)

from ...database import streams as queries
from ...database.session import Db, utcnow
from ...database.streams import _account_ids, _set_accounts, stored_selections
from ...exceptions.errors import FieldErrors
from ...models import StreamSelection
from ...nats.streams import streams_changed
from ...schemas.envelope import error_body
from ...schemas.streams import OrderIn, RuleOut, SelectionIn, SelectionOut, SelectionPatch
from ..instruments.instrument_discovery import catalogs
from . import preview as previews
from .needs import strategy_selections
from .universes import BUILT_IN


async def _catalog() -> Catalog | None:
    try:
        return await asyncio.to_thread(catalogs.get)
    except NoInstruments:
        return None


def _rule_out(rule: ExpiryRule, daily: bool = False) -> RuleOut:
    return RuleOut(
        rule=rule.rule, count=rule.count, monthly=rule.monthly, weekly=rule.weekly, label=rule.describe(daily)
    )


def to_selection(row: StreamSelection, accounts: list[int]) -> Selection:
    rule, _, counts = row.future_expiry_rule.partition(":")
    return Selection(
        id=row.id,
        name=row.name,
        kind=row.kind,
        underlyings=tuple(row.underlyings or ()),
        all_underlyings=row.all_underlyings,
        universes=tuple(row.universes or ()),
        include_options=row.include_options,
        option_expiry=ExpiryRule(
            row.option_expiry_rule, row.option_expiry_count, row.option_monthly_count, row.option_weekly_count
        ),
        include_futures=row.include_futures,
        future_expiry=ExpiryRule(rule, row.future_expiry_count, *(int(n, 16) for n in counts)),
        strikes=row.strikes,
        all_strikes=row.all_strikes,
        include_underlying=row.include_underlying,
        accounts=tuple(accounts),
        backup=row.backup_account_id,
        enabled=row.enabled,
        hot_backup=bool(row.hot_backup),
    )


def selection_out(row: StreamSelection, accounts: list[int]) -> SelectionOut:
    item = to_selection(row, accounts)
    return SelectionOut(
        id=row.id,
        name=row.name,
        kind=row.kind,
        kind_name=KIND_NAMES.get(row.kind, row.kind),
        enabled=row.enabled,
        position=row.position,
        underlyings=list(item.underlyings),
        all_underlyings=item.all_underlyings,
        universes=list(item.universes),
        include_options=item.include_options,
        option_expiry=_rule_out(item.option_expiry, item.kind == DELTA_CRYPTO),
        include_futures=item.include_futures,
        future_expiry=_rule_out(item.future_expiry),
        strikes=item.strikes,
        all_strikes=item.all_strikes,
        include_underlying=item.include_underlying,
        accounts=list(item.accounts),
        backup_account_id=item.backup,
        hot_backup=item.hot_backup,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _from_input(body: SelectionIn, selection_id: int | None = None) -> Selection:
    return Selection(
        id=selection_id,
        name=body.name,
        kind=body.kind,
        underlyings=tuple(body.underlyings),
        all_underlyings=body.all_underlyings,
        universes=tuple(body.universes),
        include_options=body.include_options,
        option_expiry=ExpiryRule(
            body.option_expiry.rule,
            body.option_expiry.count,
            body.option_expiry.monthly,
            body.option_expiry.weekly,
        ),
        include_futures=body.include_futures,
        future_expiry=ExpiryRule(
            body.future_expiry.rule,
            body.future_expiry.count,
            body.future_expiry.monthly,
            body.future_expiry.weekly,
        ),
        strikes=body.strikes,
        all_strikes=body.all_strikes,
        include_underlying=body.include_underlying,
        accounts=tuple(body.accounts),
        backup=body.backup_account_id,
        enabled=body.enabled,
        hot_backup=body.hot_backup,
    )


def cannot_stream(broker: str) -> str | None:
    if broker in STREAMS:
        return None
    name = BROKERS[broker].spec.name if broker in BROKERS else broker
    return NO_STREAM.get(broker) or f"{name} accounts can't stream market data."


async def _validated(
    db: AsyncSession, body: SelectionIn, selection_id: int | None = None, *, draft: bool = False
) -> Selection:
    try:
        selection = normalise(_from_input(body, selection_id))
    except SelectionInvalid as exc:
        raise FieldErrors({exc.field: exc.message}) from None
    if not selection.accounts and not draft:
        raise FieldErrors({"accounts": "Choose at least one account to stream from."})
    brokers = dict(await queries.account_brokers(db))
    unknown = [a for a in selection.accounts if a not in brokers]
    if unknown:
        raise FieldErrors({"accounts": "Choose accounts that exist."})
    if selection.backup is not None and selection.backup not in brokers:
        raise FieldErrors({"backup_account_id": "Choose a backup account that exists."})
    if selection.enabled:
        reason = next((r for a in selection.accounts if (r := cannot_stream(brokers[a]))), None)
        if reason:
            raise FieldErrors({"accounts": reason})
        if selection.backup is not None and (reason := cannot_stream(brokers[selection.backup])):
            raise FieldErrors({"backup_account_id": reason})
    crypto = selection.kind == DELTA_CRYPTO
    wrong = [a for a in selection.accounts if (brokers[a] == "delta") != crypto]
    if wrong:
        message = (
            "Choose Delta Exchange accounts." if crypto else "Delta Exchange accounts stream crypto only."
        )
        raise FieldErrors({"accounts": message})
    if selection.backup is not None and (brokers[selection.backup] == "delta") != crypto:
        message = (
            "Choose a Delta Exchange account." if crypto else "A Delta Exchange account streams crypto only."
        )
        raise FieldErrors({"backup_account_id": message})
    if selection.universes:
        lists = set(await queries.universe_keys(db)) | set(BUILT_IN)
        missing = [u for u in selection.universes if u not in lists]
        if missing:
            raise FieldErrors({"universes": f"Unknown stock list: {', '.join(missing)}."})
    if selection.kind == STOCK_FO and selection.underlyings:
        catalog = await _catalog()
        if catalog is not None:
            names = set(stock_fo_names(catalog))
            missing = [n for n in selection.underlyings if n not in names]
            if missing:
                raise FieldErrors({"underlyings": f"Not F&O stocks today: {', '.join(missing[:10])}."})
    if not selection.name:
        selection = replace(selection, name=await _default_name(db, selection))
    return selection


async def _default_name(db: AsyncSession, selection: Selection) -> str:
    if selection.kind == CASH_EQUITY:
        rows = {r.key: r.name for r in await queries.universes(db)} | BUILT_IN
        return "Cash: " + " + ".join(rows.get(u, u) for u in selection.universes)
    if selection.kind == DELTA_CRYPTO:
        parts = [
            p
            for p, on in (("perpetual", selection.include_futures), ("options", selection.include_options))
            if on
        ]
        return f"Crypto: {', '.join(selection.underlyings)} {' & '.join(parts)}"[:80]
    names = "All F&O stocks" if selection.all_underlyings else ", ".join(selection.underlyings[:3])
    if len(selection.underlyings) > 3:
        names += f" +{len(selection.underlyings) - 3}"
    parts = [
        p for p, on in (("options", selection.include_options), ("futures", selection.include_futures)) if on
    ]
    return f"{names} {' & '.join(parts)}"[:80]


def _apply(row: StreamSelection, selection: Selection, now: datetime) -> None:
    row.name = selection.name
    row.kind = selection.kind
    row.enabled = selection.enabled
    row.underlyings = list(selection.underlyings)
    row.all_underlyings = selection.all_underlyings
    row.universes = list(selection.universes)
    row.include_options = selection.include_options
    row.option_expiry_rule = selection.option_expiry.rule
    row.option_expiry_count = selection.option_expiry.count
    row.option_monthly_count = selection.option_expiry.monthly
    row.option_weekly_count = selection.option_expiry.weekly
    row.include_futures = selection.include_futures
    row.future_expiry_rule = selection.future_expiry.rule
    future = selection.future_expiry
    if future.monthly or future.weekly:
        row.future_expiry_rule = f"{future.rule}:{future.monthly:x}{future.weekly:x}"
    row.future_expiry_count = future.count
    row.strikes = selection.strikes
    row.all_strikes = selection.all_strikes
    row.include_underlying = selection.include_underlying
    row.backup_account_id = selection.backup
    row.hot_backup = selection.hot_backup
    row.updated_at = now


async def _get(db: AsyncSession, selection_id: int) -> StreamSelection:
    row = await queries.selection_by_id(db, selection_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This selection doesn't exist.")
    return row


async def _unassigned(
    request: Request, db: AsyncSession, catalog: Catalog, selections: list[Selection]
) -> int:
    result = await previews.build(request.app, db, catalog, selections, live=False)
    return sum(len(step.unassigned) for step in result.plan.selections)


def coverage(selection: Selection) -> tuple:
    options, futures = selection.include_options, selection.include_futures
    return (
        selection.kind,
        frozenset(selection.underlyings),
        selection.all_underlyings,
        frozenset(selection.universes),
        options,
        selection.option_expiry if options else None,
        ("all" if selection.all_strikes else selection.strikes) if options else None,
        futures,
        selection.future_expiry if futures else None,
        selection.include_underlying,
    )


def duplicate_of(
    selection: Selection, stored: Iterable[Selection], before: Selection | None = None
) -> Selection | None:
    key = coverage(selection)
    if before is not None and coverage(before) == key:
        return None
    return next((s for s in stored if s.id != selection.id and coverage(s) == key), None)


async def _duplicate(
    db: AsyncSession, selection: Selection, before: Selection | None = None
) -> JSONResponse | None:
    stored = []
    for row, accounts in await stored_selections(db):
        try:
            stored.append(normalise(to_selection(row, accounts)))
        except SelectionInvalid:
            continue
    same = duplicate_of(selection, stored, before)
    if same is None:
        return None
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=error_body(
            f"“{same.name}” already streams exactly this. Edit it to change its accounts or backup.",
            failure("conflict"),
            selection_id=same.id,
        ),
    )


async def _check_fits(request: Request, db: AsyncSession, selection: Selection) -> None:
    if not selection.enabled:
        return
    catalog = await _catalog()
    if catalog is None:
        return
    stored = [to_selection(row, accounts) for row, accounts in await stored_selections(db)]
    replaced = any(item.id is not None and item.id == selection.id for item in stored)
    after = [selection if item.id is not None and item.id == selection.id else item for item in stored]
    if not replaced:
        after.append(selection)
    stored += await strategy_selections(db, stored)
    after += await strategy_selections(db, after)
    extra = await _unassigned(request, db, catalog, after) - await _unassigned(request, db, catalog, stored)
    if extra > 0:
        raise FieldErrors(
            {
                "accounts": f"{extra:,} instruments don't fit within the streaming limits of the chosen accounts, "
                "even with the far strikes left out. Pick fewer markets or expiries, or add another account."
            }
        )


async def list_selections(db: Db) -> list[SelectionOut]:
    return [selection_out(row, accounts) for row, accounts in await stored_selections(db)]


async def create_selection(body: SelectionIn, request: Request, db: Db) -> SelectionOut | JSONResponse:
    selection = await _validated(db, body)
    if (conflict := await _duplicate(db, selection)) is not None:
        return conflict
    await _check_fits(request, db, selection)
    now = utcnow()
    position = (await queries.max_position(db)) or 0
    row = StreamSelection(position=position + 1, created_at=now)
    _apply(row, selection, now)
    queries.add_selection(db, row)
    await db.flush()
    await _set_accounts(db, row.id, selection.accounts)
    await db.commit()
    await streams_changed(request)
    return selection_out(row, list(selection.accounts))


async def update_selection(
    selection_id: int, body: SelectionPatch, request: Request, db: Db
) -> SelectionOut | JSONResponse:
    row = await _get(db, selection_id)
    accounts = (await _account_ids(db)).get(selection_id, [])
    current = selection_out(row, accounts).model_dump()
    current["backup_account_id"] = row.backup_account_id
    changes = body.model_dump(exclude_unset=True)
    merged = SelectionIn(**{**current, **changes, "kind": row.kind})
    selection = await _validated(db, merged, selection_id)
    before = _from_input(SelectionIn(**{**current, "kind": row.kind}), selection_id)
    if (conflict := await _duplicate(db, selection, before)) is not None:
        return conflict
    await _check_fits(request, db, selection)
    _apply(row, selection, utcnow())
    await _set_accounts(db, row.id, selection.accounts)
    await db.commit()
    await streams_changed(request)
    return selection_out(row, list(selection.accounts))


async def delete_selection(selection_id: int, request: Request, db: Db) -> None:
    row = await _get(db, selection_id)
    await queries.delete_selection_row(db, row)
    await db.commit()
    await streams_changed(request)


async def order_selections(body: OrderIn, request: Request, db: Db) -> list[SelectionOut]:
    rows = {row.id: row for row, _ in await stored_selections(db)}
    ordered = [i for i in body.ids if i in rows] + [i for i in rows if i not in body.ids]
    for position, selection_id in enumerate(ordered, start=1):
        rows[selection_id].position = position
    await db.commit()
    await streams_changed(request)
    return await list_selections(db)
