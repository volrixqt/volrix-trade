import secrets
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal

from fastapi import HTTPException, Request, status

from brokers import BrokerError, BrokerSpec, OrderResult, SessionExpired, TestOrderRequest
from core.scheduling.market_calendar import EXCHANGE_CASH, IST, NSE_EQ, SEGMENT_NAMES, Calendar, hhmm

from ...database import test_orders as queries
from ...database.calendar_store import current_calendar
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import TestOrder
from ...schemas.envelope import Envelope, ok
from ...schemas.test_orders import MAX_PRICE, PreviewOut, TestOrderCreate, TestOrderOut, _clean_symbol
from ..accounts.accounts_clients import broker_client, vault
from ..accounts.accounts_sessions import account_changed, clear_session, get_account, require_session
from ..accounts.static_ips import account_route

DISCOUNT = Decimal("0.95")
MIN_GAP = Decimal("0.98")


def cash_segment(exchange: str) -> str:
    return EXCHANGE_CASH.get(exchange.upper(), NSE_EQ)


def _clock(moment: datetime, now: datetime) -> str:
    local, today = moment.astimezone(IST), now.astimezone(IST).date()
    if local.date() == today:
        return hhmm(local.time())
    return f"{local.strftime('%a')} {local.day} {local.strftime('%b')} {hhmm(local.time())}"


def market_state(calendar: Calendar, segment: str, now: datetime) -> tuple[bool, str, datetime | None]:
    name = SEGMENT_NAMES[segment]
    local = now.astimezone(IST)
    day = calendar.day(segment, local.date())
    session = day.session_at(local.time())
    if session is not None:
        return True, f"{name} is open until {hhmm(session.end)} IST.", None
    following = calendar.next_open(segment, now)
    if not day.open:
        why = day.title or (day.override.reason if day.override else "") or ", ".join(day.notes) or "closed"
        reason = f"{name} is closed today ({why})"
    elif day.sessions and local.time() >= day.sessions[-1].end:
        reason = f"{name} has closed for the day"
    else:
        reason = f"{name} isn't open yet"
    when = f"; it opens {_clock(following, now)} IST." if following else "."
    return False, reason + when, following


def suggested_price(last_price: Decimal) -> Decimal:
    step = Decimal("0.05") if last_price < 250 else Decimal("1")
    price = (last_price * DISCOUNT / step).to_integral_value(rounding=ROUND_FLOOR) * step
    return max(price, step).quantize(Decimal("0.01"))


def order_out(order: TestOrder) -> TestOrderOut:
    return TestOrderOut.model_validate(order, from_attributes=True)


def _apply(order: TestOrder, result: OrderResult) -> None:
    order.state = result.state
    order.broker_status = result.broker_status
    order.exchange_order_id = result.exchange_order_id or order.exchange_order_id
    order.message = result.message
    order.updated_at = utcnow()


async def _expire_session(db, account_id: int, exc: SessionExpired, request: Request | None = None) -> None:
    account = await get_account(db, account_id)
    clear_session(account)
    account.last_error = exc.message
    await db.commit()
    if request is not None:
        await account_changed(request, account_id)


def require_test_orders(spec: BrokerSpec) -> None:
    if not spec.test_orders:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{spec.name} has no NSE test order. Place a small order from the Orders page instead.",
        )


async def preview(
    account_id: int, request: Request, db: Db, symbol: str | None = None
) -> Envelope[PreviewOut]:
    account = await get_account(db, account_id)
    broker = broker_client(request, account.broker, await account_route(request, db, account))
    require_test_orders(broker.spec)
    try:
        chosen = _clean_symbol(symbol or broker.spec.default_test_symbol)
    except ValueError as exc:
        raise FieldErrors({"symbol": str(exc)}) from None
    session = require_session(request, account)
    credentials = vault(request).decrypt(account.credentials)
    now = utcnow()
    is_open, note, following = market_state(
        await current_calendar(db, now), cash_segment(broker.spec.exchange), now
    )
    await db.commit()
    try:
        last = await broker.last_price(credentials, session, broker.spec.exchange, chosen)
    except SessionExpired as exc:
        await _expire_session(db, account_id, exc, request)
        raise
    return ok(
        PreviewOut(
            symbol=chosen,
            exchange=broker.spec.exchange,
            last_price=last,
            suggested_price=suggested_price(last) if last else None,
            market_open=is_open,
            after_market=not is_open,
            market_note=note,
            next_open=following,
            max_price=MAX_PRICE,
        )
    )


async def list_test_orders(account_id: int, db: Db) -> Envelope[list[TestOrderOut]]:
    await get_account(db, account_id)
    orders = await queries.latest_test_orders(db, account_id)
    return ok([order_out(order) for order in orders])


async def place_test_order(
    account_id: int, body: TestOrderCreate, request: Request, db: Db
) -> Envelope[TestOrderOut]:
    account = await get_account(db, account_id)
    open_order = await queries.pending_test_order_id(db, account_id)
    if open_order is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Cancel the open test order before placing another.")
    broker = broker_client(request, account.broker, await account_route(request, db, account))
    require_test_orders(broker.spec)
    session = require_session(request, account)
    credentials = vault(request).decrypt(account.credentials)
    now = utcnow()
    is_open, note, _ = market_state(await current_calendar(db, now), cash_segment(broker.spec.exchange), now)
    await db.commit()
    if body.after_market and is_open:
        raise FieldErrors({"after_market": f"{note} Send a regular order, not an after-market one."})

    price = Decimal(body.price)
    try:
        last = await broker.last_price(credentials, session, broker.spec.exchange, body.symbol)
        if last is not None and price > last * MIN_GAP:
            raise FieldErrors(
                {
                    "price": f"Set the price at least 2% below the last price (₹{last}) so the order "
                    f"stays pending. Try ₹{suggested_price(last)}."
                }
            )
        request_order = TestOrderRequest(
            symbol=body.symbol,
            price=price,
            after_market=body.after_market,
            tag="vx" + secrets.token_hex(6),
            exchange=broker.spec.exchange,
        )
        result = await broker.place_test_order(credentials, session, request_order)
    except SessionExpired as exc:
        await _expire_session(db, account_id, exc, request)
        raise

    now = utcnow()
    order = TestOrder(
        account_id=account_id,
        broker_order_id=result.order_id,
        tag=request_order.tag,
        exchange=request_order.exchange,
        symbol=request_order.symbol,
        quantity=request_order.quantity,
        price=str(price),
        after_market=request_order.after_market,
        state=result.state,
        placed_at=now,
        updated_at=now,
    )
    _apply(order, result)
    queries.add_test_order(db, order)
    await db.commit()
    return ok(order_out(order))


async def _order_action(order_id: int, request: Request, db: Db, *, cancel: bool) -> TestOrderOut:
    order = await queries.test_order_by_id(db, order_id)
    if not order:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This test order doesn't exist.")
    account = await get_account(db, order.account_id)
    session = require_session(request, account)
    credentials = vault(request).decrypt(account.credentials)
    broker = broker_client(request, account.broker, await account_route(request, db, account))
    broker_order_id, exchange_order_id = order.broker_order_id, order.exchange_order_id
    after_market, account_id = order.after_market, account.id
    await db.commit()
    try:
        if cancel:
            result = await broker.cancel_order(
                credentials,
                session,
                broker_order_id,
                after_market=after_market,
                exchange_order_id=exchange_order_id,
            )
        else:
            result = await broker.order_status(
                credentials, session, broker_order_id, after_market=after_market
            )
    except SessionExpired as exc:
        await _expire_session(db, account_id, exc, request)
        raise
    except BrokerError:
        raise
    order = await queries.test_order_by_id(db, order_id)
    if not order:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This test order doesn't exist.")
    _apply(order, result)
    await db.commit()
    return order_out(order)


async def refresh_test_order(order_id: int, request: Request, db: Db) -> Envelope[TestOrderOut]:
    return ok(await _order_action(order_id, request, db, cancel=False))


async def cancel_test_order(order_id: int, request: Request, db: Db) -> Envelope[TestOrderOut]:
    return ok(await _order_action(order_id, request, db, cancel=True))
