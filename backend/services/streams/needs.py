from __future__ import annotations

import logging
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from core.streams import (
    COMMODITIES,
    COMMODITY_UNDERLYINGS,
    INDEX_OPTIONS,
    INDEX_UNDERLYINGS,
    STOCK_FO,
    ExpiryRule,
    Selection,
    SelectionInvalid,
    normalise,
)
from core.streams.resolve import (
    CASH_EQUITY,
    DELTA_CRYPTO,
    INDEX_FUTURES,
    MONTHLY,
    NEAREST,
    NEAREST_PLUS_MONTHLY,
)

from ...database import streams as queries
from ...models import Strategy

ACTIVE_STATES = ("starting", "running", "waiting")
DELTA_NAMES = ("BTC", "ETH", "BTCUSD", "ETHUSD")
INDIAN_KINDS = (INDEX_OPTIONS, INDEX_FUTURES, STOCK_FO, CASH_EQUITY, COMMODITIES)
SHAPES = {
    INDEX_OPTIONS: dict(
        include_options=True,
        option_expiry=ExpiryRule(NEAREST_PLUS_MONTHLY, 2),
        include_futures=True,
        future_expiry=ExpiryRule(NEAREST, 2),
        strikes=20,
    ),
    STOCK_FO: dict(
        include_options=True,
        option_expiry=ExpiryRule(MONTHLY, 3),
        include_futures=True,
        future_expiry=ExpiryRule(NEAREST, 3),
        strikes=20,
    ),
    COMMODITIES: dict(
        include_options=True,
        option_expiry=ExpiryRule(NEAREST, 2),
        include_futures=True,
        future_expiry=ExpiryRule(NEAREST, 3),
        strikes=20,
    ),
    DELTA_CRYPTO: dict(
        include_options=True,
        option_expiry=ExpiryRule(NEAREST, 2),
        include_futures=True,
        strikes=10,
    ),
}

log = logging.getLogger("volrix.streams")


def kind_of(name: str, segment: str | None) -> str:
    segment = (segment or "").upper()
    if segment.startswith("DELTA") or name in DELTA_NAMES:
        return DELTA_CRYPTO
    if name in INDEX_UNDERLYINGS:
        return INDEX_OPTIONS
    if name in COMMODITY_UNDERLYINGS or segment.startswith("MCX"):
        return COMMODITIES
    return STOCK_FO


def underlying_name(name: str) -> str:
    return {"BTCUSD": "BTC", "ETHUSD": "ETH"}.get(name, name)


def wanted(rows: Sequence[Strategy]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in rows:
        params = row.params or {}
        names = params.get("symbols") or [params.get("symbol")]
        for raw in names:
            name = str(raw or "").strip().upper()
            if not name:
                continue
            kind = kind_of(name, params.get("segment"))
            names_of = out.setdefault(kind, [])
            name = underlying_name(name)
            if name not in names_of:
                names_of.append(name)
    return out


def accounts_for(kind: str, names: Sequence[str], stored: Sequence[Selection]) -> tuple[int, ...]:
    enabled = [s for s in stored if s.enabled and s.accounts]
    for selection in enabled:
        if selection.kind == kind and set(names) & set(selection.underlyings):
            return selection.accounts
    for selection in enabled:
        if selection.kind == kind:
            return selection.accounts
    if kind in INDIAN_KINDS:
        for selection in enabled:
            if selection.kind in INDIAN_KINDS and selection.kind != COMMODITIES:
                return selection.accounts
    return ()


def _shape(kind: str, names: Sequence[str], accounts: tuple[int, ...]) -> Selection:
    label = f"Strategies: {', '.join(names)}"
    return normalise(
        Selection(id=None, name=label, kind=kind, underlyings=tuple(names), accounts=accounts, **SHAPES[kind])
    )


def selections_for(wants: dict[str, list[str]], stored: Sequence[Selection]) -> tuple[list[Selection], list[str]]:
    out: list[Selection] = []
    warnings: list[str] = []
    for kind, names in wants.items():
        accounts = accounts_for(kind, names, stored)
        label = f"Strategies: {', '.join(names)}"
        if not accounts:
            warnings.append(f"{label}: no streaming account streams this market; add a selection for it.")
            continue
        try:
            out.append(_shape(kind, names, accounts))
        except SelectionInvalid as exc:
            warnings.append(f"{label}: {exc.message}")
    return out, warnings


def needed_selections(wants: dict[str, list[str]]) -> list[Selection]:
    out: list[Selection] = []
    for kind, names in wants.items():
        try:
            out.append(_shape(kind, names, ()))
        except SelectionInvalid:
            continue
    return out


async def running_strategies(db: AsyncSession) -> list[Strategy]:
    rows = await queries.strategies_wanted(db, ACTIVE_STATES)
    return list(rows.all())


async def strategy_selections(db: AsyncSession, stored: Sequence[Selection]) -> list[Selection]:
    rows = await running_strategies(db)
    found, warnings = selections_for(wanted(rows), stored)
    for warning in warnings:
        log.warning("%s", warning)
    return found


__all__ = ["kind_of", "needed_selections", "running_strategies", "selections_for", "strategy_selections", "wanted"]
