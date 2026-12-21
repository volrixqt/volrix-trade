from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date
from typing import Annotated

from fastapi import HTTPException, Query, status

from core.catalog.delta_catalog import DeltaCatalog, delta_segment
from core.catalog.instrument_catalog import (
    BROKER_NAMES,
    Catalog,
    CatalogCache,
    Invalid,
    NoInstruments,
    NotFound,
    kept_days,
)
from core.catalog.instruments import BROKER_IDS, current_dir

from ...config.settings import settings
from ...database.session import Db
from ...schemas.instrument_discovery import (
    BrokerFormatsOut,
    ChainOut,
    DaysOut,
    ExpiriesOut,
    ExpiryOut,
    FormatExampleOut,
    FormatOut,
    FormatsOut,
    FoundOut,
    FutureOut,
    FuturesOut,
    UnderlyingOut,
    UnderlyingsOut,
)
from ...schemas.instruments import InstrumentOut
from . import delta
from .refresh import account_brokers

catalogs = CatalogCache(settings.data_dir, keep=3)

CATALOG_IDLE = 600.0
CATALOG_CHECK = 60.0
log = logging.getLogger("volrix.instruments")
DELTA_HINT = " For Delta Exchange (BTC, ETH options and perpetuals) use segment DELTA_FO."
NO_DELTA = "Delta Exchange's product list isn't downloaded yet. Refresh the instruments and try again."


async def drop_idle_catalogs() -> None:
    while True:
        await asyncio.sleep(CATALOG_CHECK)
        try:
            dropped = catalogs.drop_idle(CATALOG_IDLE)
        except Exception:
            log.exception("Couldn't drop the idle instrument catalogs")
            continue
        if dropped:
            log.info("Closed the instrument catalog of %s after %d minutes without use", ", ".join(dropped), int(CATALOG_IDLE // 60))


Day = Annotated[
    date | None, Query(alias="date", description="A kept day (YYYY-MM-DD); default the current one.")
]
UnderlyingSegment = Annotated[
    str | None,
    Query(
        description="NSE_FO, BSE_FO, MCX_FO, NSE_EQ, BSE_EQ or DELTA_FO (Delta Exchange: BTC, ETH and other "
        "crypto); when omitted the Indian segments, and Delta Exchange's matches too when q is given"
    ),
]
DerivativeSegment = Annotated[
    str | None,
    Query(
        description="NSE_FO, BSE_FO, MCX_FO or DELTA_FO (Delta Exchange: BTC, ETH options and perpetuals); "
        "found from the underlying when omitted"
    ),
]


async def _run[T](day: date | None, work: Callable[[Catalog], T]) -> T:
    def job() -> T:
        return work(catalogs.get(day))

    try:
        return await asyncio.to_thread(job)
    except NoInstruments as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from None
    except NotFound as exc:
        hint = DELTA_HINT if exc.message.startswith("No underlying") else ""
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message + hint) from None
    except Invalid as exc:
        hint = DELTA_HINT if exc.field == "segment" else ""
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.message + hint) from None


def _delta_catalog() -> DeltaCatalog:
    products = delta.current()
    if products is None:
        raise HTTPException(status.HTTP_409_CONFLICT, NO_DELTA)
    return DeltaCatalog(products)


async def _delta[T](work: Callable[[DeltaCatalog], T]) -> T:
    try:
        return work(_delta_catalog())
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from None
    except Invalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.message) from None


async def _either[T](
    underlying: str, segment: str | None, day: date | None, work: Callable[[Catalog], T], other: Callable[[DeltaCatalog], T]
) -> T:
    if delta_segment(segment):
        return await _delta(other)
    try:
        return await _run(day, work)
    except HTTPException as exc:
        products = delta.current()
        if exc.status_code != 404 or segment or products is None or not DeltaCatalog(products).has(underlying):
            raise
    return await _delta(other)


def _upper(value: str | None) -> str | None:
    value = (value or "").strip().upper()
    return value or None


async def instrument_days() -> DaysOut:
    folder = current_dir(settings.data_dir)
    return DaysOut(
        current=date.fromisoformat(folder.name) if folder else None,
        days=kept_days(settings.data_dir),
        retention_days=settings.instrument_retention_days,
    )


async def list_underlyings(
    segment: str | None = None,
    q: str | None = Query(None, max_length=40),
    limit: int = Query(500, ge=1, le=25000),
    day: Day = None,
) -> UnderlyingsOut:
    def listed(cat: Catalog | None, found: list) -> UnderlyingsOut:
        return UnderlyingsOut(
            date=cat.day if cat is not None else _delta_catalog().today,
            total=len(found),
            truncated=len(found) > limit,
            results=[UnderlyingOut.of(u) for u in found[:limit]],
        )

    if delta_segment(segment):
        return await _delta(lambda dc: listed(None, dc.list_underlyings(q)))
    products = delta.current() if segment is None and (q or "").strip() else None
    extra = DeltaCatalog(products).list_underlyings(q) if products is not None else []
    wanted = (q or "").strip().upper()

    def work(cat: Catalog) -> UnderlyingsOut:
        found = cat.list_underlyings(_upper(segment), q)
        exact = [u for u in extra if wanted and u.name == wanted]
        return listed(cat, exact + found + [u for u in extra if u not in exact])

    return await _run(day, work)


async def list_expiries(
    underlying: str = Query(..., max_length=40),
    segment: str | None = None,
    type: str | None = Query(None, description="OPT or FUT; both when omitted"),
    day: Day = None,
) -> ExpiriesOut:
    kind = _upper(type)

    def work(cat: Catalog) -> ExpiriesOut:
        expiries = cat.expiries(underlying, _upper(segment), kind)
        item = cat.underlying(underlying, _upper(segment))
        return ExpiriesOut(
            date=cat.day,
            underlying=item.name,
            segment=item.segment,
            exchange=item.exchange,
            type=kind,
            expiries=[ExpiryOut.of(e) for e in expiries],
        )

    def other(dc: DeltaCatalog) -> ExpiriesOut:
        expiries = dc.expiries(underlying, kind)
        item = dc.underlying(underlying)
        return ExpiriesOut(
            date=dc.today,
            underlying=item.name,
            segment=item.segment,
            exchange=item.exchange,
            type=kind,
            expiries=[ExpiryOut.of(e) for e in expiries],
        )

    return await _either(underlying, segment, day, work, other)


def _broker_list(value: str | None) -> list[str] | None:
    if value is None or not value.strip():
        return None
    names = [b.strip().lower() for b in value.split(",") if b.strip()]
    if names == ["all"]:
        return list(BROKER_IDS)
    unknown = [b for b in names if b not in BROKER_IDS]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Unknown broker {', '.join(unknown)}. Use {', '.join(BROKER_IDS)} or all.",
        )
    return names


async def option_chain(
    db: Db,
    underlying: str = Query(..., max_length=40),
    expiry: str = Query("nearest", description="nearest, next, monthly, next_monthly or YYYY-MM-DD"),
    segment: str | None = None,
    brokers: str | None = Query(
        None, description="Comma-separated, or all; default the brokers with an account"
    ),
    day: Day = None,
) -> ChainOut:
    wanted = _broker_list(brokers)
    if wanted is None:
        wanted = await account_brokers(db)
    return await _either(
        underlying,
        segment,
        day,
        lambda cat: ChainOut.of(cat.chain(underlying, expiry, _upper(segment), wanted)),
        lambda dc: ChainOut.of(dc.chain(underlying, expiry)),
    )


async def list_futures(
    underlying: str = Query(..., max_length=40),
    segment: str | None = None,
    day: Day = None,
) -> FuturesOut:
    def work(cat: Catalog) -> FuturesOut:
        futures = cat.futures(underlying, _upper(segment))
        item = cat.underlying(underlying, _upper(segment))
        return FuturesOut(
            date=cat.day,
            underlying=item.name,
            segment=item.segment,
            futures=[
                FutureOut(**InstrumentOut.of(f).model_dump(), days_to_expiry=(f.expiry - cat.day).days)
                for f in futures
            ],
        )

    def other(dc: DeltaCatalog) -> FuturesOut:
        item = dc.underlying(underlying)
        return FuturesOut(
            date=dc.today,
            underlying=item.name,
            segment=item.segment,
            futures=[
                FutureOut(
                    **InstrumentOut.of(f).model_dump(),
                    days_to_expiry=(f.expiry - dc.today).days if f.expiry else None,
                )
                for f in dc.futures(underlying)
            ],
        )

    return await _either(underlying, segment, day, work, other)


async def resolve_instrument(
    underlying: str | None = Query(None, max_length=40),
    symbol: str | None = Query(None, max_length=60, description="A cash or index symbol, e.g. RELIANCE"),
    segment: str | None = None,
    expiry: str = Query("nearest", description="nearest, next, monthly, next_monthly or YYYY-MM-DD"),
    type: str | None = Query(None, description="CE, PE or FUT (with underlying)"),
    strike: str | None = Query(None, max_length=20),
    day: Day = None,
) -> FoundOut:
    if bool(underlying and underlying.strip()) == bool(symbol and symbol.strip()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Give either underlying (with type, expiry and strike) or symbol (with segment).",
        )

    def work(cat: Catalog) -> FoundOut:
        if symbol:
            found = cat.resolve_symbol(symbol, _upper(segment) or "NSE_EQ")
        else:
            if not type:
                raise Invalid("type", "Give type: CE, PE or FUT.")
            found = cat.resolve(underlying, type, segment=_upper(segment), expiry=expiry, strike=strike)
        return FoundOut(date=cat.day, instrument=InstrumentOut.of(found))

    def other(dc: DeltaCatalog) -> FoundOut:
        if not type:
            raise Invalid("type", "Give type: CE, PE or FUT.")
        found = dc.resolve(underlying or symbol or "", type, expiry=expiry, strike=strike)
        products = delta.current()
        product = products.get(found.key) if products is not None else None
        return FoundOut(date=dc.today, instrument=delta.out(product) if product else InstrumentOut.of(found))

    if symbol and not delta_segment(segment):
        return await _run(day, work)
    return await _either(underlying or symbol or "", segment, day, work, other)


def _delta_found(found: object) -> FoundOut:
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such Delta Exchange product. search_instruments finds them.")
    return FoundOut(date=_delta_catalog().today, instrument=delta.out(found))


def _delta_product(symbol: str | None, token: str | None) -> object:
    products = delta.current()
    if products is None:
        raise HTTPException(status.HTTP_409_CONFLICT, NO_DELTA)
    if token and token.strip().isdigit():
        return products.get(f"DELTA_FO:{token.strip()}")
    wanted = (symbol or "").strip().upper()
    return next((p for p in products.products.values() if p.symbol.upper() == wanted), None)


async def instrument_by_token(
    segment: str,
    token: str = Query(..., max_length=20),
    day: Day = None,
) -> FoundOut:
    if delta_segment(segment):
        return _delta_found(_delta_product(None, token))
    return await _run(
        day,
        lambda cat: FoundOut(date=cat.day, instrument=InstrumentOut.of(cat.by_token(_upper(segment), token))),
    )


async def instrument_by_broker_symbol(
    broker: str,
    symbol: str | None = Query(None, max_length=80),
    token: str | None = Query(None, max_length=30),
    segment: str | None = None,
    day: Day = None,
) -> FoundOut:
    def work(cat: Catalog) -> FoundOut:
        found = cat.by_broker(broker.strip().lower(), symbol=symbol, token=token, segment=_upper(segment))
        return FoundOut(date=cat.day, instrument=InstrumentOut.of(found))

    if broker.strip().lower() == "delta" or delta_segment(segment):
        return _delta_found(_delta_product(symbol, token))
    return await _run(day, work)


async def symbol_formats(day: Day = None) -> FormatsOut:
    def work(cat: Catalog) -> FormatsOut:
        by_broker: dict[str, list[FormatOut]] = {}
        for f in cat.formats():
            by_broker.setdefault(f.broker, []).append(
                FormatOut(
                    exchange=f.exchange,
                    kind=f.kind,
                    pattern=f.pattern,
                    description=f.description,
                    examples=[
                        FormatExampleOut(key=e.key, symbol=e.symbol, display_name=e.display_name)
                        for e in f.examples
                    ],
                    total=f.total,
                    matched=f.matched,
                )
            )
        return FormatsOut(
            date=cat.day,
            brokers=[
                BrokerFormatsOut(broker=b, name=BROKER_NAMES[b], formats=by_broker[b])
                for b in cat.brokers
                if b in by_broker
            ],
        )

    return await _run(day, work)
