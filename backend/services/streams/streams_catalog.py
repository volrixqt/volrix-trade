from __future__ import annotations

import asyncio

from brokers import BROKERS
from brokers.shared.capabilities import STREAMS
from core.streams import (
    CASH_EQUITY,
    COMMODITIES,
    DELTA_CRYPTO,
    INDEX_FUTURES,
    INDEX_OPTIONS,
    KIND_NAMES,
    KINDS,
    RULES,
    STOCK_FO,
    allowed_underlyings,
)
from core.streams import delta as delta_streams
from core.streams.resolve import DEFAULT_STRIKES, FUTURE_DEFAULT, MAX_STRIKES, OPTION_DEFAULT
from core.streams.volrix_stocks import VOLRIX_STOCKS

from ...database import streams as queries
from ...database.session import Db, utcnow
from ...schemas.streams import (
    CatalogOut,
    KindOut,
    RuleChoice,
    RuleIn,
    StreamAccountOut,
    StreamLimitsOut,
    UnderlyingOption,
    UnstreamableAccountOut,
)
from ..accounts.accounts_sessions import session_active
from ..instruments import delta as delta_master
from .streams import _catalog, cannot_stream

VOLRIX_STOCK_SET = frozenset(VOLRIX_STOCKS)

KIND_HELP = {
    INDEX_OPTIONS: "Option chains around the ATM for NIFTY, BANKNIFTY, SENSEX and other index derivatives.",
    INDEX_FUTURES: "Index futures by rolling expiry, with the index itself.",
    STOCK_FO: "Options and futures of F&O stocks, all of them or the ones you pick.",
    CASH_EQUITY: "NSE stocks from index lists or your own lists.",
    COMMODITIES: "MCX futures and options; the ATM comes from the related future.",
    DELTA_CRYPTO: (
        "BTC and ETH on Delta Exchange, around the clock: the perpetual and options by nearest expiry, "
        "the ATM from Delta's index. Options bring the index for Greeks."
    ),
}
RULE_LABELS = {
    "nearest": "Nearest expiries",
    "monthly": "Monthly expiries",
    "next_monthly": "Next monthly",
    "nearest_plus_monthly": "Nearest + current monthly",
    "nearest_and_monthly": "Weekly + monthly",
}


def _limits_out(broker: str) -> StreamLimitsOut:
    limits = STREAMS[broker]
    return StreamLimitsOut(
        broker=broker,
        name=BROKERS[broker].spec.name,
        connections=limits.connections,
        per_connection=limits.per_connection,
        total=limits.total,
        unit=limits.unit,
        verified=limits.verified,
        oi=dict(limits.oi),
        note=limits.note,
        sources=list(limits.sources),
        recommended=limits.recommended,
        caution=limits.caution,
    )


async def stream_catalog(db: Db) -> CatalogOut:
    catalog = await _catalog()
    accounts = await queries.accounts_in_order(db)
    kinds = []
    for kind in KINDS:
        if kind == DELTA_CRYPTO:
            kinds.append(await _delta_kind())
            continue
        items = await asyncio.to_thread(allowed_underlyings, catalog, kind) if catalog else []
        kinds.append(
            KindOut(
                kind=kind,
                name=KIND_NAMES[kind],
                description=KIND_HELP[kind],
                underlyings=[
                    UnderlyingOption(
                        name=u.name,
                        segment=u.segment,
                        lot_size=u.lot_size,
                        nearest_expiry=u.nearest_expiry,
                        options="OPT" in u.expiries,
                        futures="FUT" in u.expiries,
                        volrix=kind != STOCK_FO or u.name in VOLRIX_STOCK_SET,
                    )
                    for u in items
                ],
            )
        )
    out_accounts = []
    unstreamable = []
    for account in accounts:
        limits = STREAMS.get(account.broker)
        if limits is None:
            unstreamable.append(
                UnstreamableAccountOut(
                    id=account.id,
                    label=account.label,
                    broker=account.broker,
                    broker_name=BROKERS[account.broker].spec.name,
                    reason=cannot_stream(account.broker) or "",
                )
            )
            continue
        out_accounts.append(
            StreamAccountOut(
                id=account.id,
                label=account.label,
                broker=account.broker,
                broker_name=BROKERS[account.broker].spec.name,
                logged_in=session_active(account) or limits.public,
                capacity=limits.total,
                verified=limits.verified,
                no_oi=[s for s, v in limits.oi.items() if v == "no"],
                oi_unverified=[s for s, v in limits.oi.items() if v == "unverified"],
                recommended=limits.recommended,
                caution=limits.caution,
            )
        )
    return CatalogOut(
        date=catalog.day if catalog else None,
        kinds=kinds,
        rules=[RuleChoice(rule=r, label=RULE_LABELS[r], takes_count=r != "next_monthly") for r in RULES],
        defaults={
            "strikes": DEFAULT_STRIKES,
            "option_expiry": RuleIn(rule=OPTION_DEFAULT.rule, count=OPTION_DEFAULT.count),
            "future_expiry": RuleIn(rule=FUTURE_DEFAULT.rule, count=FUTURE_DEFAULT.count),
        },
        max_strikes=MAX_STRIKES,
        brokers=[_limits_out(b) for b in STREAMS],
        accounts=out_accounts,
        unstreamable=unstreamable,
    )


async def _delta_kind() -> KindOut:
    products = await asyncio.to_thread(delta_master.current)
    items = delta_streams.underlyings(products, utcnow())
    return KindOut(
        kind=DELTA_CRYPTO,
        name=KIND_NAMES[DELTA_CRYPTO],
        description=KIND_HELP[DELTA_CRYPTO],
        underlyings=[
            UnderlyingOption(
                name=u.name,
                segment="DELTA_FO",
                lot_size=1,
                nearest_expiry=u.nearest_expiry,
                options=u.expiries > 0,
                futures=u.perpetual is not None,
            )
            for u in items
        ],
    )
