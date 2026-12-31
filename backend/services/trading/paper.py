from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.paper import exchange
from brokers.paper.exchange import LIVE, Market, Refused, Ticket
from core.catalog import delta_products
from core.catalog.lots import lot_value
from core.marketdata import store
from core.messaging.messaging import CALENDAR_UPDATED, PAPER, decode, encode
from core.scheduling.market_calendar import IST, SEGMENT_NAMES, Calendar
from core.security.signing import require

from ...database import orders_paper as queries
from ...database.calendar_store import current_calendar
from ...database.session import ReadSessionLocal, SessionLocal, utcnow
from ...models import BrokerAccount, PaperOrder
from ...nats.paper import leg_prices
from ..access.crypto import VaultError
from ..ticker.hub import hub_of
from .test_orders import market_state

log = logging.getLogger("volrix.paper")

BROKER = "paper"
CALENDAR_TTL = 30.0
LEGS_RETRY_SECONDS = 5.0
MIDNIGHT_CARRY_MINUTES = 2
LIVE_FRESH_SECONDS = 30
CLOSE_FRESH_SECONDS = 180
SESSION_CACHE_SIZE = 256
SESSION_ENDED = "The Paper broker session has ended. Log in to this account again."


class MarketDataDown(Exception):
    pass


def price_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def price_value(value: str | None) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def ticket_of(row: PaperOrder) -> Ticket:
    return Ticket(
        symbol=row.symbol,
        side=row.side,
        quantity=row.quantity,
        order_type=row.order_type,
        validity=row.validity,
        after_market=row.after_market,
        price=price_value(row.price),
        trigger_price=price_value(row.trigger_price),
        status=row.status,
        filled_qty=row.filled_qty,
        average_price=price_value(row.average_price),
        message=row.message,
        session_date=row.session_date,
        triggered_at=row.triggered_at,
        filled_at=row.filled_at,
        modifications=row.modifications,
    )


def store_ticket(row: PaperOrder, ticket: Ticket, now: datetime) -> bool:
    values = {
        "order_type": ticket.order_type,
        "price": price_text(ticket.price),
        "trigger_price": price_text(ticket.trigger_price),
        "status": ticket.status,
        "filled_qty": ticket.filled_qty,
        "average_price": price_text(ticket.average_price),
        "message": ticket.message,
        "session_date": ticket.session_date,
        "triggered_at": ticket.triggered_at,
        "filled_at": ticket.filled_at,
        "modifications": ticket.modifications,
    }
    changed = {name: value for name, value in values.items() if getattr(row, name) != value}
    for name, value in changed.items():
        setattr(row, name, value)
    if changed:
        row.updated_at = now
    return bool(changed)


def order_row(row: PaperOrder) -> dict[str, Any]:
    return {
        "order_id": str(row.id),
        "client_id": row.client_id,
        "instrument": row.instrument,
        "symbol": row.symbol,
        "exchange": row.exchange,
        "after_market": row.after_market,
        "side": row.side,
        "quantity": row.quantity,
        "order_type": row.order_type,
        "product": row.product,
        "validity": row.validity,
        "price": row.price,
        "trigger_price": row.trigger_price,
        "status": row.status,
        "filled_qty": row.filled_qty,
        "average_price": row.average_price,
        "message": row.message,
        "placed_at": row.placed_at.isoformat(),
        "filled_at": row.filled_at.isoformat() if row.filled_at else None,
        "updated_at": row.updated_at.isoformat(),
    }


def fill_day(row: PaperOrder) -> date | None:
    if row.session_date is not None:
        return row.session_date
    return row.filled_at.astimezone(IST).date() if row.filled_at else None


def _fills() -> dict[str, Any]:
    return {"buy": 0, "sell": 0, "buy_value": Decimal(0), "sell_value": Decimal(0)}


def _segment() -> dict[str, Any]:
    return {"fills": _fills(), "net": 0, "cost": None, "realised": Decimal(0)}


FIRST = datetime.min.replace(tzinfo=IST)


def fill_order(row: PaperOrder) -> tuple[bool, datetime]:
    return (row.filled_at is None, row.filled_at or FIRST)


def _replay(segment: dict[str, Any], side: str, quantity: int, average: Decimal) -> None:
    fills = segment["fills"]
    fills[side] += quantity
    fills[f"{side}_value"] += average * quantity
    signed = quantity if side == "buy" else -quantity
    net, cost = segment["net"], segment["cost"]
    if net == 0 or (net > 0) == (signed > 0):
        held = abs(net)
        segment["cost"] = average if net == 0 or cost is None else (cost * held + average * quantity) / (held + quantity)
    else:
        closing = min(quantity, abs(net))
        segment["realised"] += (average - cost) * closing * (1 if net > 0 else -1)
        if quantity > abs(net):
            segment["cost"] = average
        elif quantity == abs(net):
            segment["cost"] = None
    segment["net"] = net + signed


def positions_of(
    rows: list[PaperOrder],
    today: date,
    lot_sizes: dict[str, int | Decimal],
    last_prices: dict[str, Decimal | None],
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in sorted(rows, key=fill_order):
        if not row.filled_qty:
            continue
        average = price_value(row.average_price)
        day = fill_day(row)
        if average is None or (row.product == "INTRADAY" and day != today):
            continue
        group = groups.setdefault(
            (row.instrument, row.product), {"row": row, "segment": _segment(), "today": False, "before": 0}
        )
        group["row"] = row
        earlier = day is not None and day < today
        segment = group["segment"]
        if segment["net"] == 0 and (earlier or not group["today"]):
            segment = group["segment"] = _segment()
        if not earlier:
            group["today"] = True
        _replay(segment, "buy" if row.side == "BUY" else "sell", row.filled_qty, average)
        if earlier:
            group["before"] = segment["net"]
    out = []
    for (key, product), group in groups.items():
        if not group["before"] and not group["today"]:
            continue
        segment = group["segment"]
        fills = segment["fills"]
        buy, sell = fills["buy"], fills["sell"]
        if not buy and not sell:
            continue
        buy_avg = fills["buy_value"] / buy if buy else None
        sell_avg = fills["sell_value"] / sell if sell else None
        net = segment["net"]
        net_avg = segment["cost"] if net else None
        lot = lot_sizes.get(key)
        last = last_prices.get(key)
        realised = None
        if lot is not None:
            realised = segment["realised"] * lot
        unrealised = None
        if lot is not None:
            if net == 0:
                unrealised = Decimal(0)
            elif last is not None and net_avg is not None:
                unrealised = (last - net_avg) * net * lot
        pnl = None if realised is None or unrealised is None else realised + unrealised
        row = group["row"]
        out.append(
            {
                "instrument": key,
                "symbol": row.symbol,
                "exchange": row.exchange,
                "product": product,
                "net_qty": net,
                "buy_qty": buy,
                "sell_qty": sell,
                "overnight_qty": group["before"] if product != "INTRADAY" else 0,
                "buy_avg": price_text(buy_avg),
                "sell_avg": price_text(sell_avg),
                "net_avg": price_text(net_avg),
                "last_price": price_text(last),
                "realised_pnl": price_text(realised),
                "unrealised_pnl": price_text(unrealised),
                "pnl": price_text(pnl),
            }
        )
    return out


def trade_row(row: PaperOrder) -> dict[str, Any]:
    return {
        "trade_id": f"T{row.id}",
        "order_id": str(row.id),
        "quantity": row.filled_qty,
        "price": row.average_price,
        "at": row.filled_at.isoformat() if row.filled_at else None,
    }


def day_start(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), IST)


def ist_of(ms: int | float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, IST)


def positive(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        found = Decimal(str(value))
    except InvalidOperation:
        return None
    return found if found.is_finite() and found > 0 else None


def stale_traded(price: Any, at: Any, today: date, now: datetime | None) -> datetime | None:
    if now is None or positive(price) is None or isinstance(at, bool) or not isinstance(at, int | float):
        return None
    when = ist_of(at)
    if when.date() != today or now.timestamp() * 1000 - at <= LIVE_FRESH_SECONDS * 1000:
        return None
    return when


def traded(price: Any, at: Any, today: date, now: datetime | None = None) -> dict[str, Any] | None:
    last = positive(price)
    if last is None or isinstance(at, bool) or not isinstance(at, int | float):
        return None
    when = ist_of(at)
    if when.date() != today:
        return None
    if now is not None and now.timestamp() * 1000 - at > LIVE_FRESH_SECONDS * 1000:
        return None
    return {"last": last, "last_said": "the last traded price", "last_at": f" at {when:%H:%M:%S} IST"}


def leg_price(
    reply: dict[str, Any] | None, key: str, today: date, now: datetime | None = None
) -> dict[str, Any] | None:
    if not reply:
        return None
    held = (reply.get("prices") or {}).get(key)
    if not isinstance(held, list) or len(held) < 2:
        return None
    found = traded(held[0], held[1], today, now)
    if found is None:
        return None
    quote = (reply.get("quotes") or {}).get(key)
    if isinstance(quote, list) and len(quote) >= 3 and isinstance(quote[2], int | float):
        bid, ask = positive(quote[0]), positive(quote[1])
        if bid is not None or ask is not None:
            found.update(bid=bid, ask=ask, quote_at=f" at {ist_of(quote[2]):%H:%M:%S} IST")
    return found


class PaperExchange:
    def __init__(self, app: FastAPI, *, now: Callable[[], datetime] = utcnow):
        self.app = app
        self.now = now
        self._calendar: tuple[float, Calendar] | None = None
        self.legs_retry_at = 0.0
        self.leg_priced: dict[str, bool] = {}
        self.leases: dict[int, frozenset[str]] = {}
        self.leased: frozenset[str] = frozenset()
        self.watcher: int | None = None
        self.lease_task: asyncio.Task | None = None
        self.sessions: dict[str, tuple[int, datetime, str]] = {}

    async def calendar(self, db: AsyncSession | None, now: datetime) -> Calendar:
        cached = self._calendar
        if cached and time.monotonic() - cached[0] < CALENDAR_TTL:
            return cached[1]
        if db is None:
            async with ReadSessionLocal() as reader:
                calendar = await current_calendar(reader, now)
        else:
            calendar = await current_calendar(db, now)
        self._calendar = (time.monotonic(), calendar)
        return calendar

    def after_midnight(self) -> bool:
        moment = self.now().astimezone(IST)
        return moment.hour == 0 and moment.minute < MIDNIGHT_CARRY_MINUTES

    async def closed_price(self, key: str, today: date) -> dict[str, Any] | None:
        redis = getattr(self.app.state, "redis", None)
        if redis is None:
            raise MarketDataDown("Market data storage (Redis) isn't configured.")
        try:
            latest = await store.latest(redis, key, today)
            if latest is None and key.startswith("DELTA_") and self.after_midnight():
                latest = await store.latest(redis, key, today - timedelta(days=1))
        except Exception as exc:
            raise MarketDataDown(
                f"Market data storage (Redis) isn't reachable ({type(exc).__name__})."
            ) from None
        if latest is None:
            return None
        return {
            "last": Decimal(latest.close) / 100,
            "last_said": f"the close of the {ist_of(latest.minute):%H:%M} minute",
            "last_at": " (no live price)",
            "closed_at": ist_of(latest.minute + 60_000),
        }

    async def ask_legs(self, keys: list[str]) -> dict[str, Any] | None:
        if not keys or time.monotonic() < self.legs_retry_at:
            return None
        reply = await leg_prices(self.app, keys)
        if reply is None:
            self.legs_retry_at = time.monotonic() + LEGS_RETRY_SECONDS
        return reply

    def leased_price(self, key: str, today: date, now: datetime | None = None) -> dict[str, Any] | None:
        held = hub_of(self.app).last.get(key)
        return None if held is None else traded(held.price, held.ts, today, now)

    def _stale_live(
        self, reply: dict[str, Any] | None, key: str, today: date, now: datetime | None
    ) -> datetime | None:
        candidates: list[datetime] = []
        held = (reply.get("prices") or {}).get(key) if reply else None
        if isinstance(held, list) and len(held) >= 2:
            when = stale_traded(held[0], held[1], today, now)
            if when is not None:
                candidates.append(when)
        leased = hub_of(self.app).last.get(key)
        if leased is not None:
            when = stale_traded(leased.price, leased.ts, today, now)
            if when is not None:
                candidates.append(when)
        return max(candidates) if candidates else None

    async def live_prices(
        self,
        keys: list[str],
        today: date,
        now: datetime | None = None,
        stale: dict[str, datetime] | None = None,
    ) -> dict[str, dict[str, Any]]:
        reply = await self.ask_legs(keys)
        found: dict[str, dict[str, Any]] = {}
        for key in keys:
            price = leg_price(reply, key, today, now)
            self.leg_priced[key] = price is not None
            if price is None:
                price = self.leased_price(key, today, now)
            if price is not None:
                found[key] = price
            elif stale is not None:
                when = self._stale_live(reply, key, today, now)
                if when is not None:
                    stale[key] = when
        return found

    async def markets(
        self, db: AsyncSession | None, instruments: list[str], now: datetime
    ) -> dict[str, Market]:
        today = now.astimezone(IST).date()
        states: dict[str, tuple[bool, str, datetime | None]] = {}
        for instrument in dict.fromkeys(instruments):
            segment = instrument.partition(":")[0]
            if segment in SEGMENT_NAMES:
                states[instrument] = market_state(await self.calendar(db, now), segment, now)
            else:
                states[instrument] = (False, f"{segment} can't be traded.", None)
        stale_live: dict[str, datetime] = {}
        live = await self.live_prices([key for key, state in states.items() if state[0]], today, now, stale_live)
        out: dict[str, Market] = {}
        for instrument, (is_open, reason, following) in states.items():
            price = live.get(instrument) if is_open else None
            stale_at = stale_live.get(instrument) if is_open and price is None else None
            if is_open and price is None:
                price = await self.closed_price(instrument, today)
                closed_at = price.pop("closed_at", None) if price else None
                if closed_at is not None and (now - closed_at).total_seconds() > CLOSE_FRESH_SECONDS:
                    if stale_at is None or closed_at > stale_at:
                        stale_at = closed_at
                    price = None
                elif price is not None:
                    stale_at = None
            delta = instrument.partition(":")[0] == delta_products.SEGMENT
            out[instrument] = Market(
                now=now,
                today=today,
                open=is_open,
                reason=reason,
                next_open=following,
                good_till_cancelled=delta,
                currency="$" if delta else "₹",
                stale_at=stale_at,
                **{"last": None, **(price or {})},
            )
        return out

    async def market(self, db: AsyncSession | None, instrument: str, now: datetime) -> Market:
        return (await self.markets(db, [instrument], now))[instrument]

    def lease(self, account_id: int, keys: set[str]) -> None:
        wanted = frozenset(key for key in keys if self.leg_priced.get(key) is False)
        if wanted:
            self.leases[account_id] = wanted
        else:
            self.leases.pop(account_id, None)
        if not self.leases and not self.leased and self.watcher is None:
            return
        if self.lease_task is None or self.lease_task.done():
            self.lease_task = asyncio.create_task(self.hold_lease())

    async def hold_lease(self) -> None:
        hub = hub_of(self.app)
        try:
            wanted = frozenset().union(*self.leases.values())
            if wanted == self.leased and wanted:
                await hub.keep()
            while wanted != self.leased:
                if self.watcher is None:
                    self.watcher = await hub.watch(wanted)
                elif wanted:
                    await hub.change(self.watcher, wanted)
                else:
                    watcher, self.watcher = self.watcher, None
                    await hub.unwatch(watcher)
                self.leased = wanted
                wanted = frozenset().union(*self.leases.values())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Couldn't lease the ticks of the paper orders' instruments", exc_info=True)

    async def account(self, db: AsyncSession, token: Any) -> BrokerAccount | None:
        if not isinstance(token, str) or not token:
            return None
        now = self.now()
        cached = self.sessions.get(token)
        if cached is not None:
            account_id, expires_at, sealed = cached
            if expires_at > now:
                row = await queries.account_by_id(db, account_id)
                if (
                    row is not None
                    and row.broker == BROKER
                    and row.session == sealed
                    and row.session_expires_at is not None
                    and row.session_expires_at > now
                ):
                    return row
            self.sessions.pop(token, None)
        rows = await queries.logged_in_accounts(db, BROKER, now)
        vault = self.app.state.vault
        for row in rows:
            try:
                session = vault.decrypt(row.session)
            except VaultError:
                continue
            if session.get("access_token") == token:
                self.remember(token, row, now)
                return row
        return None

    def remember(self, token: str, row: BrokerAccount, now: datetime) -> None:
        if row.session is None or row.session_expires_at is None:
            return
        if len(self.sessions) >= SESSION_CACHE_SIZE:
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            while len(self.sessions) >= SESSION_CACHE_SIZE:
                self.sessions.pop(next(iter(self.sessions)))
        self.sessions[token] = (row.id, row.session_expires_at, row.session)

    async def handle(self, op: str, data: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"op_{op}", None)
        if handler is None:
            return {"ok": False, "error": f"Unknown paper broker call {op!r}."}
        async with ReadSessionLocal() as db:
            account = await self.account(db, data.get("token"))
        if account is None:
            return {"ok": False, "kind": "session", "error": SESSION_ENDED}
        try:
            return await handler(None, account.id, data)
        except Refused as exc:
            return {"ok": False, "error": exc.message}
        except MarketDataDown as exc:
            return {"ok": False, "kind": "unavailable", "error": str(exc)}

    def _new_order(
        self, account_id: int, client_id: str, instrument: str, order: dict[str, Any], ticket: Ticket, now: datetime
    ) -> PaperOrder:
        row = PaperOrder(
            account_id=account_id,
            client_id=client_id,
            instrument=instrument,
            symbol=ticket.symbol,
            exchange=str(order.get("exchange") or ""),
            side=ticket.side,
            quantity=ticket.quantity,
            order_type=ticket.order_type,
            product=str(order.get("product") or ""),
            validity=ticket.validity,
            after_market=ticket.after_market,
            status=ticket.status,
            placed_at=now,
            updated_at=now,
        )
        store_ticket(row, ticket, now)
        return row

    async def op_place(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        order = data.get("order") or {}
        client_id = str(order.get("client_id") or "")
        if not client_id:
            raise Refused("The order has no client id.")
        if db is None:
            async with ReadSessionLocal() as reader:
                existing = await queries.order_by_client(reader, account_id, client_id)
        else:
            existing = await queries.order_by_client(db, account_id, client_id)
        if existing is not None:
            return self._placed(existing)
        now = self.now()
        instrument = f"{order.get('segment')}:{order.get('token')}"
        ticket = Ticket(
            symbol=str(order.get("symbol") or instrument),
            side=str(order.get("side")),
            quantity=int(order.get("quantity") or 0),
            order_type=str(order.get("order_type")),
            validity=str(order.get("validity") or "DAY"),
            after_market=bool(order.get("after_market")),
            price=price_value(order.get("price")),
            trigger_price=price_value(order.get("trigger_price")),
        )
        try:
            market = await self.market(db, instrument, now)
        except MarketDataDown as exc:
            ticket.status, ticket.message = exchange.REJECTED, str(exc)
        else:
            exchange.admit(ticket, market)
        if db is not None:
            if ticket.live:
                self.lease(account_id, set(self.leases.get(account_id, ())) | {instrument})
            row = self._new_order(account_id, client_id, instrument, order, ticket, now)
            queries.add_order(db, row)
            await db.flush()
            log.info("Paper order %s %s %s: %s", row.id, ticket.side, ticket.symbol, ticket.status)
            return self._placed(row)
        try:
            async with SessionLocal() as writer:
                existing = await queries.order_by_client(writer, account_id, client_id)
                if existing is not None:
                    return self._placed(existing)
                row = self._new_order(account_id, client_id, instrument, order, ticket, now)
                queries.add_order(writer, row)
                await writer.flush()
                reply = self._placed(row)
                order_id = row.id
                await writer.commit()
        except IntegrityError:
            async with ReadSessionLocal() as reader:
                existing = await queries.order_by_client(reader, account_id, client_id)
            if existing is not None:
                return self._placed(existing)
            raise
        if ticket.live:
            self.lease(account_id, set(self.leases.get(account_id, ())) | {instrument})
        log.info("Paper order %s %s %s: %s", order_id, ticket.side, ticket.symbol, ticket.status)
        return reply

    @staticmethod
    def _placed(row: PaperOrder) -> dict[str, Any]:
        rejected = row.message or "Rejected." if row.status == exchange.REJECTED else None
        return {"ok": True, "order_id": str(row.id), "rejected": rejected, "order": order_row(row)}

    async def advance(self, db: AsyncSession | None, account_id: int) -> None:
        if db is not None:
            rows = (await queries.live_orders(db, account_id, LIVE)).all()
            if not rows:
                self.lease(account_id, set())
                return
            now = self.now()
            markets = await self.markets(db, [row.instrument for row in rows], now)
            still: set[str] = set()
            for row in rows:
                ticket = ticket_of(row)
                exchange.advance(ticket, markets[row.instrument])
                if store_ticket(row, ticket, now) and not ticket.live:
                    log.info("Paper order %s %s: %s", row.id, row.symbol, ticket.status)
                if ticket.live:
                    still.add(row.instrument)
            self.lease(account_id, still)
            return
        async with ReadSessionLocal() as reader:
            rows = (await queries.live_orders(reader, account_id, LIVE)).all()
        if not rows:
            self.lease(account_id, set())
            return
        now = self.now()
        markets = await self.markets(None, [row.instrument for row in rows], now)
        changed = False
        still = set()
        for row in rows:
            ticket = ticket_of(row)
            exchange.advance(ticket, markets[row.instrument])
            if store_ticket(row, ticket, now):
                changed = True
            if ticket.live:
                still.add(row.instrument)
        if not changed:
            self.lease(account_id, still)
            return
        still = set()
        finished: list[tuple[int, str, str]] = []
        async with SessionLocal() as writer:
            live_rows = (await queries.live_orders(writer, account_id, LIVE)).all()
            for row in live_rows:
                market = markets.get(row.instrument)
                if market is None:
                    still.add(row.instrument)
                    continue
                ticket = ticket_of(row)
                exchange.advance(ticket, market)
                if store_ticket(row, ticket, now) and not ticket.live:
                    finished.append((row.id, row.symbol, ticket.status))
                if ticket.live:
                    still.add(row.instrument)
            await writer.commit()
        for order_id, symbol, status_name in finished:
            log.info("Paper order %s %s: %s", order_id, symbol, status_name)
        self.lease(account_id, still)

    async def today(self, db: AsyncSession, account_id: int) -> list[PaperOrder]:
        since = day_start(self.now().astimezone(IST).date())
        return list((await queries.orders_live_or_since(db, account_id, LIVE, since)).all())

    async def op_orders(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        await self.advance(db, account_id)
        if db is None:
            async with ReadSessionLocal() as reader:
                rows = await self.today(reader, account_id)
        else:
            rows = await self.today(db, account_id)
        return {"ok": True, "orders": [order_row(row) for row in rows]}

    async def op_trades(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        await self.advance(db, account_id)
        if db is None:
            async with ReadSessionLocal() as reader:
                rows = await self.today(reader, account_id)
        else:
            rows = await self.today(db, account_id)
        return {"ok": True, "trades": [trade_row(row) for row in rows if row.filled_qty]}

    async def op_positions(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        await self.advance(db, account_id)
        if db is None:
            async with ReadSessionLocal() as reader:
                rows = list((await queries.filled_orders(reader, account_id)).all())
        else:
            rows = list((await queries.filled_orders(db, account_id)).all())
        today = self.now().astimezone(IST).date()
        keys = sorted({row.instrument for row in rows})
        return {
            "ok": True,
            "positions": positions_of(
                rows, today, await self.lot_sizes(keys), await self.last_prices(keys, today)
            ),
        }

    async def lot_sizes(self, keys: list[str]) -> dict[str, int | Decimal]:
        delta = [key for key in keys if delta_products.is_delta_key(key)]
        indian = [key for key in keys if not delta_products.is_delta_key(key)]
        sizes: dict[str, int | Decimal] = {}
        if delta:
            sizes.update(await self.contract_values(delta))
        if not indian:
            return sizes
        from ..instruments.instrument_discovery import catalogs

        try:
            found = await asyncio.to_thread(lambda: catalogs.get(None).get_many(indian))
        except Exception as exc:
            log.warning("Paper positions: no instrument list for lot sizes (%s)", type(exc).__name__)
            return sizes
        sizes.update(
            {key: lot_value(item.segment, item.name, max(int(item.lot_size or 1), 1)) for key, item in found.items()}
        )
        return sizes

    async def contract_values(self, keys: list[str]) -> dict[str, Decimal]:
        from ..instruments import delta as delta_master

        try:
            products = await asyncio.to_thread(delta_master.current)
        except Exception as exc:
            log.warning("Paper positions: no Delta product list (%s)", type(exc).__name__)
            return {}
        if products is None:
            return {}
        values: dict[str, Decimal] = {}
        for key in keys:
            product = products.get(key)
            if product is not None and product.contract_value:
                values[key] = product.contract_value
        return values

    async def last_prices(self, keys: list[str], today: date) -> dict[str, Decimal | None]:
        reply = await self.ask_legs(keys)
        prices: dict[str, Decimal | None] = {}
        for key in keys:
            found = leg_price(reply, key, today)
            if found is None:
                try:
                    found = await self.closed_price(key, today)
                except MarketDataDown:
                    found = None
            prices[key] = found["last"] if found else None
        return prices

    async def _row(self, db: AsyncSession, account_id: int, data: dict[str, Any]) -> PaperOrder:
        try:
            order_id = int(str(data.get("order_id")))
        except ValueError:
            raise Refused("There is no such paper order.") from None
        row = await queries.order_by_id(db, order_id)
        if row is None or row.account_id != account_id:
            raise Refused("There is no such paper order.")
        return row

    async def _live_ticket(
        self, db: AsyncSession, row: PaperOrder, action: str, now: datetime, market: Market | None = None
    ) -> tuple[Ticket, Market]:
        ticket = ticket_of(row)
        if market is None:
            market = await self.market(db, row.instrument, now)
        exchange.advance(ticket, market)
        if not ticket.live:
            store_ticket(row, ticket, now)
            await db.commit()
            raise Refused(f"This order is {ticket.status.lower()} and can't be {action}.")
        return ticket, market

    async def op_modify(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        if db is not None:
            row = await self._row(db, account_id, data)
            now = self.now()
            ticket, market = await self._live_ticket(db, row, "modified", now)
            exchange.amend(
                ticket,
                market,
                str(data.get("order_type") or row.order_type),
                price_value(data.get("price")),
                price_value(data.get("trigger_price")),
            )
            store_ticket(row, ticket, now)
            return {"ok": True, "order_id": str(row.id)}
        async with ReadSessionLocal() as reader:
            row = await self._row(reader, account_id, data)
        if row.status not in LIVE:
            raise Refused(f"This order is {row.status.lower()} and can't be modified.")
        now = self.now()
        market = await self.market(None, row.instrument, now)
        async with SessionLocal() as writer:
            row = await self._row(writer, account_id, data)
            ticket, market = await self._live_ticket(writer, row, "modified", now, market=market)
            exchange.amend(
                ticket,
                market,
                str(data.get("order_type") or row.order_type),
                price_value(data.get("price")),
                price_value(data.get("trigger_price")),
            )
            store_ticket(row, ticket, now)
            order_id = str(row.id)
            await writer.commit()
        return {"ok": True, "order_id": order_id}

    async def op_cancel(self, db: AsyncSession | None, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        if db is not None:
            row = await self._row(db, account_id, data)
            now = self.now()
            ticket, _ = await self._live_ticket(db, row, "cancelled", now)
            exchange.cancel(ticket)
            store_ticket(row, ticket, now)
            return {"ok": True, "order_id": str(row.id)}
        async with ReadSessionLocal() as reader:
            row = await self._row(reader, account_id, data)
        if row.status not in LIVE:
            raise Refused(f"This order is {row.status.lower()} and can't be cancelled.")
        now = self.now()
        market = await self.market(None, row.instrument, now)
        async with SessionLocal() as writer:
            row = await self._row(writer, account_id, data)
            ticket, _ = await self._live_ticket(writer, row, "cancelled", now, market=market)
            exchange.cancel(ticket)
            store_ticket(row, ticket, now)
            order_id = str(row.id)
            await writer.commit()
        return {"ok": True, "order_id": order_id}

    def calendar_changed(self) -> None:
        self._calendar = None


async def run(app: FastAPI) -> None:
    messaging = app.state.messaging
    while not messaging.connected:  # noqa: ASYNC110
        await asyncio.sleep(0.5)
    paper: PaperExchange = app.state.paper

    async def on_request(message) -> None:
        op = message.subject.rsplit(".", 1)[-1]
        try:
            reply = await paper.handle(op, decode(message.data))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Paper broker call %s failed", op)
            reply = {"ok": False, "kind": "unavailable", "error": "The paper broker failed on this call."}
        try:
            await message.respond(encode(reply))
        except Exception:
            log.warning("Couldn't answer a paper broker call %s", op, exc_info=True)

    async def on_calendar(_message) -> None:
        paper.calendar_changed()

    await messaging.nc.subscribe(PAPER.format(op="*"), cb=require(on_request))
    await messaging.nc.subscribe(CALENDAR_UPDATED, cb=on_calendar)
    log.info("Paper broker ready")
    await asyncio.Event().wait()
