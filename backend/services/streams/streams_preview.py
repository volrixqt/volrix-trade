from __future__ import annotations

from collections import Counter
from collections.abc import Collection

from fastapi import HTTPException, Request, status

from brokers import BROKERS
from core.streams import CASH_EQUITY, listed_by, unlisted

from ...database.session import Db
from ...database.streams import stored_selections
from ...schemas.streams import (
    AccountCount,
    AccountPreview,
    AlwaysOnInstrument,
    AlwaysOnPreview,
    BackupPreview,
    ExpiryPreview,
    OverlapOut,
    PreviewIn,
    PreviewOut,
    QuoteSource,
    Sample,
    SelectionPreview,
    Totals,
    UnderlyingPreview,
    UnlistedOut,
)
from . import preview as previews
from .needs import strategy_selections
from .streams import _catalog, _validated, to_selection

SAMPLES_PER_SELECTION = 3
SAMPLES_PER_ACCOUNT = 8
ALWAYS_ON_LABEL = "Always on"


def overlaps(
    items: list[tuple[int | None, str, bool, Collection[str], Collection[str]]],
) -> list[list[OverlapOut]]:
    keys = [frozenset(item[3]) for item in items]
    carried = [frozenset(item[4]) for item in items]
    out = []
    for index in range(len(items)):
        found = [
            OverlapOut(id=other[0], name=other[1], count=len(keys[index] & carried[at]))
            for at, other in enumerate(items)
            if at != index and other[2] and not keys[index].isdisjoint(carried[at])
        ]
        out.append(sorted(found, key=lambda o: -o.count))
    return out


def _preview_out(result: previews.Preview, drafts: set[int]) -> PreviewOut:
    plan = result.plan
    names = {s.resolved.selection.id: s.resolved.selection.label for s in plan.selections}
    shared = overlaps(
        [
            (
                s.selection.id,
                s.selection.label,
                s.selection.enabled,
                s.resolved.keys,
                [k for keys in s.by_account.values() for k in keys],
            )
            for s in plan.selections
        ]
    )
    selections = []
    for index, step in enumerate(plan.selections):
        resolved, selection = step.resolved, step.selection
        selections.append(
            SelectionPreview(
                id=selection.id,
                draft=index in drafts,
                name=selection.label,
                kind=selection.kind,
                enabled=selection.enabled,
                listed=resolved.listed,
                instruments=len(resolved.keys),
                duplicates=resolved.duplicates,
                shared=step.shared,
                deduplicated=step.deduplicated,
                per_account=[
                    AccountCount(account_id=a, count=len(keys)) for a, keys in step.by_account.items()
                ],
                unassigned=len(step.unassigned),
                unavailable=len(step.unavailable),
                unavailable_by=dict(Counter(resolved.instruments[k].name for k in step.unavailable)),
                unlisted=[UnlistedOut(**group.__dict__) for group in unlisted(step)],
                listed_by=listed_by(step, plan.accounts, resolved.keys) if selection.enabled else {},
                unavailable_listed_by=listed_by(step, plan.accounts, step.unavailable)
                if step.unavailable
                else {},
                trimmed=len(step.trimmed),
                trimmed_by=dict(Counter(resolved.instruments[k].name for k in step.trimmed)),
                kept=step.kept,
                greeks_added=len(resolved.greeks_keys),
                estimated=resolved.estimated,
                underlyings=[
                    UnderlyingPreview(
                        name=u.name,
                        segment=u.segment,
                        reference=u.reference,
                        price=u.price,
                        quoted_by=next(
                            (
                                result.quotes.by[e.reference]
                                for e in u.expiries
                                if e.reference in result.quotes.by
                            ),
                            None,
                        ),
                        expiries=[ExpiryPreview(**e.__dict__) for e in u.expiries],
                        futures=u.futures,
                        greeks_futures=u.greeks_futures,
                        instruments=u.instruments,
                        estimated=u.estimated,
                        perpetual=u.perpetual,
                    )
                    for u in resolved.underlyings
                ],
                backup=BackupPreview(**step.backup.__dict__) if step.backup else None,
                warnings=resolved.warnings + step.warnings,
                errors=resolved.errors + step.errors,
                overlaps=shared[index],
            )
        )
    accounts = []
    for account_id, load in plan.accounts.items():
        broker = load.account.broker
        samples: list[Sample] = [
            Sample(key=i.key, symbol=previews.sample_symbol(i, broker), selection=ALWAYS_ON_LABEL)
            for i in plan.always_on.instruments
            if plan.always_on.by_key.get(i.key) == account_id
        ][:SAMPLES_PER_SELECTION]
        for step in plan.selections:
            for key in step.by_account.get(account_id, [])[:SAMPLES_PER_SELECTION]:
                instrument = load.keys.get(key) or step.resolved.instruments[key]
                samples.append(
                    Sample(
                        key=key,
                        symbol=previews.sample_symbol(instrument, broker),
                        selection=names.get(step.selection.id, step.selection.label),
                    )
                )
        accounts.append(
            AccountPreview(
                id=account_id,
                label=load.account.label,
                broker=broker,
                broker_name=BROKERS[broker].spec.name,
                logged_in=load.account.logged_in,
                instruments=len(load.keys),
                used=load.slots,
                capacity=load.capacity,
                per_connection=load.limits.per_connection,
                connections=load.connections,
                max_connections=load.limits.connections,
                unit=load.limits.unit,
                verified=load.limits.verified,
                oi=load.oi(),
                no_oi=load.no_oi,
                oi_unverified=load.oi_unverified,
                segments=dict(load.segments),
                samples=samples[:SAMPLES_PER_ACCOUNT],
                hot_backup=load.hot_backup,
                hot_instruments=load.hot_instruments,
            )
        )
    underlying_of = {r.key: r.underlying for r in result.references}
    quotes = [
        QuoteSource(
            key=key,
            underlying=underlying_of.get(key, key),
            price=price,
            account_id=result.quotes.by[key],
            broker=result.accounts[result.quotes.by[key]].broker,
        )
        for key, price in result.quotes.prices.items()
    ]
    estimated = any(s.estimated for s in selections if s.enabled)
    warnings = list(result.quotes.problems)
    if not result.live and any(s.underlyings and s.kind != CASH_EQUITY for s in selections):
        warnings.append(
            "Counted without live prices: option strikes are placed around the middle of each chain."
        )
    return PreviewOut(
        date=result.catalog.day,
        trading_days=result.trading_days,
        live=result.live,
        totals=Totals(
            listed=plan.listed,
            streamed=plan.streamed,
            deduplicated=plan.deduplicated,
            unassigned=sum(len(s.unassigned) for s in plan.selections),
            greeks_added=len(
                {k for s in plan.selections if s.selection.enabled for k in s.resolved.greeks_keys}
            ),
            estimated=estimated,
        ),
        always_on=AlwaysOnPreview(
            instruments=[
                AlwaysOnInstrument(
                    key=i.key, symbol=i.display_name or i.symbol, account_id=plan.always_on.by_key.get(i.key)
                )
                for i in plan.always_on.instruments
            ],
            warnings=list(plan.always_on.warnings),
        ),
        selections=selections,
        accounts=accounts,
        quotes=quotes,
        warnings=warnings,
    )


async def preview(body: PreviewIn, request: Request, db: Db) -> PreviewOut:
    catalog = await _catalog()
    if catalog is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Instrument lists haven't been downloaded yet. Use Update instruments on the Brokers page.",
        )
    selections = [to_selection(row, accounts) for row, accounts in await stored_selections(db)]
    drafts: set[int] = set()
    if body.draft is not None:
        draft = await _validated(db, body.draft, body.draft_id, draft=True)
        replaced = next(
            (i for i, s in enumerate(selections) if s.id is not None and s.id == body.draft_id), None
        )
        if replaced is None:
            selections.append(draft)
            drafts.add(len(selections) - 1)
        else:
            selections[replaced] = draft
            drafts.add(replaced)
    for item in body.drafts:
        selections.append(await _validated(db, item, draft=True))
        drafts.add(len(selections) - 1)
    selections += await strategy_selections(db, selections)
    result = await previews.build(request.app, db, catalog, selections, live=body.quotes)
    return _preview_out(result, drafts)
