from __future__ import annotations

import asyncio
from typing import Any

from brokers.shared.capabilities import INDEX_CODES
from core.catalog.delta_products import DeltaProducts, product_id_of
from core.greeks import rules as greek_rules
from core.marketdata.plan import BrokerToken, PlanAccount, PlanContract, PlannedInstrument, StreamPlan
from core.marketdata.ticks import split_key
from core.streams.delta import DELTA_CRYPTO

from ...database.session import ReadSessionLocal, utcnow
from ..instruments import delta as delta_master
from ..instruments.instrument_discovery import catalogs
from . import preview as previews


def _tokens(instrument, brokers: set[str]) -> dict[str, BrokerToken]:
    tokens = {}
    for broker in brokers:
        mapped = instrument.brokers.get(broker)
        if mapped is not None:
            tokens[broker] = BrokerToken(
                str(mapped.token),
                str(mapped.exchange),
                str(mapped.symbol),
                int(mapped.lot_size or 0),
            )
        elif (code := INDEX_CODES.get(broker, {}).get(instrument.key)) is not None:
            tokens[broker] = BrokerToken(str(code[2]), code[0], instrument.display_name or instrument.symbol)
    return tokens


def _contract(instrument, products: DeltaProducts | None) -> PlanContract | None:
    kind = instrument.instrument_type
    if instrument.segment not in greek_rules.OPTION_SEGMENTS or kind not in ("CE", "PE", "FUT"):
        return None
    if instrument.expiry is None:
        return None
    expires_at = contract_value = None
    if instrument.segment == greek_rules.DELTA_SEGMENT:
        product_id = product_id_of(instrument.key)
        product = (
            products.products.get(product_id) if products is not None and product_id is not None else None
        )
        if product is None or product.settlement_time is None:
            return None
        expires_at = round(product.settlement_time.timestamp() * 1000)
        contract_value = float(product.contract_value) if product.contract_value else None
    return PlanContract(
        instrument.name,
        kind,
        instrument.expiry.isoformat(),
        None if instrument.strike is None else float(instrument.strike),
        expires_at,
        contract_value,
    )


def _spots(catalog, instruments: list[PlannedInstrument]) -> dict[str, str]:
    out = {}
    for item in instruments:
        contract = item.contract
        if contract is None or contract.kind not in ("CE", "PE"):
            continue
        segment = split_key(item.key)[0]
        path = greek_rules.path_for(segment, contract.name)
        spot = None
        if path == greek_rules.PATH_D:
            spot = greek_rules.DELTA_INDEXES.get(contract.name)
        elif path == greek_rules.PATH_A:
            found = catalog.underlyings.get((segment, contract.name)) if catalog is not None else None
            spot = found.underlying_key if found is not None else None
        if spot:
            out[f"{segment}|{contract.name}"] = spot
    return out


def plan_from_preview(result: previews.Preview, products: DeltaProducts | None = None) -> StreamPlan:
    accounts = result.accounts
    instruments: list[PlannedInstrument] = []
    seen: set[str] = set()
    used: set[int] = set()
    warnings: list[str] = list(result.quotes.problems)
    errors: list[str] = []
    refresh = [
        s.resolved.refresh_at for s in result.plan.selections if s.selection.enabled and s.resolved.refresh_at
    ]
    always_on = result.plan.always_on
    warnings.extend(always_on.warnings)
    for instrument in always_on.instruments:
        account_id = always_on.by_key.get(instrument.key)
        if account_id not in accounts or instrument.key in seen:
            continue
        seen.add(instrument.key)
        instruments.append(
            PlannedInstrument(
                key=instrument.key,
                symbol=instrument.display_name or instrument.symbol,
                primary=account_id,
                tokens=_tokens(instrument, {accounts[account_id].broker}),
                contract=_contract(instrument, products),
            )
        )
        used.add(account_id)
    for step in result.plan.selections:
        selection = step.selection
        if not selection.enabled:
            continue
        warnings.extend(f"{selection.label}: {w}" for w in step.resolved.warnings + step.warnings)
        errors.extend(f"{selection.label}: {e}" for e in step.resolved.errors + step.errors)
        for account_id, keys in step.by_account.items():
            if account_id not in accounts:
                continue
            backup = selection.backup
            if backup not in accounts or backup == account_id:
                backup = None
            brokers = {accounts[account_id].broker}
            if backup is not None:
                brokers.add(accounts[backup].broker)
            for key in keys:
                if key in seen:
                    continue
                seen.add(key)
                instrument = step.resolved.instruments[key]
                tokens = _tokens(instrument, brokers)
                effective_backup = (
                    backup if backup is not None and accounts[backup].broker in tokens else None
                )
                instruments.append(
                    PlannedInstrument(
                        key=key,
                        symbol=instrument.display_name or instrument.symbol,
                        primary=account_id,
                        backup=effective_backup,
                        hot=bool(selection.hot_backup and effective_backup is not None),
                        tokens=tokens,
                        contract=_contract(instrument, products),
                    )
                )
                used.add(account_id)
                if effective_backup is not None:
                    used.add(effective_backup)
    return StreamPlan(
        day=result.catalog.day.isoformat(),
        built_at=utcnow().isoformat(timespec="seconds"),
        accounts={a: PlanAccount(a, accounts[a].broker, accounts[a].label) for a in sorted(used)},
        instruments=instruments,
        warnings=warnings,
        errors=errors,
        refresh_at=min(refresh).isoformat() if refresh else "",
        spots=_spots(result.catalog, instruments),
    )


async def stream_plan(
    app, quotes: bool, keep: list[str] | None = None, round_the_clock: bool = False
) -> dict[str, Any]:
    from .needs import strategy_selections
    from .streams import stored_selections, to_selection

    try:
        catalog = await asyncio.to_thread(catalogs.get)
    except Exception:
        return {"ok": False, "error": "Instrument lists haven't been downloaded yet."}
    async with ReadSessionLocal() as db:
        selections = [to_selection(row, accounts) for row, accounts in await stored_selections(db)]
        selections += await strategy_selections(db, selections)
        if round_the_clock:
            selections = [s for s in selections if s.kind == DELTA_CRYPTO]
        result = await previews.build(app, db, catalog, selections, live=quotes, keep=keep or ())
    products = await asyncio.to_thread(delta_master.current)
    return plan_from_preview(result, products).to_payload()
