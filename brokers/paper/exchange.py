from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from ..shared.base import IST

OPEN = "OPEN"
TRIGGER_PENDING = "TRIGGER PENDING"
AMO_RECEIVED = "AMO REQ RECEIVED"
COMPLETE = "COMPLETE"
CANCELLED = "CANCELLED"
REJECTED = "REJECTED"
LIVE = (OPEN, TRIGGER_PENDING, AMO_RECEIVED)
STOPS = ("SL", "SL_M")
AT_MARKET = ("MARKET", "SL_M")

EXPIRED = "Expired: not executed by the end of the session."
IOC_UNFILLED = "IOC order not executed at once, so it was cancelled."


class Refused(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Market:
    now: datetime
    today: date
    open: bool
    reason: str
    next_open: datetime | None
    last: Decimal | None
    good_till_cancelled: bool = False
    currency: str = "₹"
    bid: Decimal | None = None
    ask: Decimal | None = None
    last_said: str = "the last price"
    last_at: str = ""
    quote_at: str = ""
    stale_at: datetime | None = None


@dataclass
class Ticket:
    symbol: str
    side: str
    quantity: int
    order_type: str
    validity: str
    after_market: bool
    price: Decimal | None
    trigger_price: Decimal | None
    status: str = OPEN
    filled_qty: int = 0
    average_price: Decimal | None = None
    message: str | None = None
    session_date: date | None = None
    triggered_at: datetime | None = None
    filled_at: datetime | None = None
    modifications: int = 0

    @property
    def buy(self) -> bool:
        return self.side == "BUY"

    @property
    def live(self) -> bool:
        return self.status in LIVE


def rupees(value: Decimal, currency: str = "₹") -> str:
    return f"{currency}{value:,.2f}"


def touch(market: Market, buy: bool) -> tuple[Decimal | None, str]:
    best = market.ask if buy else market.bid
    if best is not None and best > 0:
        return best, f"the live {'ask' if buy else 'bid'} {rupees(best, market.currency)}{market.quote_at}"
    return market.last, last_said(market)


def last_said(market: Market) -> str:
    if market.last is None:
        return market.last_said
    return f"{market.last_said} {rupees(market.last, market.currency)}{market.last_at}"


def admit(ticket: Ticket, market: Market) -> None:
    if not market.open and not ticket.after_market:
        _reject(
            ticket,
            f"{market.reason} Send it as an after-market order (AMO) to queue it for the next session.",
        )
        return
    if ticket.order_type in STOPS and market.last is not None:
        try:
            _check_trigger(ticket, market.last, market.currency)
        except Refused as exc:
            _reject(ticket, exc.message)
            return
    if not market.open:
        ticket.status = AMO_RECEIVED
        ticket.session_date = market.next_open.astimezone(IST).date() if market.next_open else market.today
        return
    if market.last is None:
        _reject(ticket, no_price(ticket.symbol, market.stale_at))
        return
    _go_live(ticket, market)


def advance(ticket: Ticket, market: Market) -> None:
    if not ticket.live:
        return
    if _expired(ticket, market):
        ticket.status, ticket.message = CANCELLED, EXPIRED
        return
    if ticket.status == AMO_RECEIVED:
        if market.open and market.last is not None:
            _go_live(ticket, market)
        return
    _match(ticket, market, taker=False)


def amend(
    ticket: Ticket,
    market: Market,
    order_type: str,
    price: Decimal | None,
    trigger_price: Decimal | None,
) -> None:
    if not ticket.live:
        raise Refused(f"This order is {ticket.status.lower()} and can't be modified.")
    triggered = ticket.status == OPEN and ticket.order_type in STOPS
    changed = Ticket(
        **{**ticket.__dict__, "order_type": order_type, "price": price, "trigger_price": trigger_price}
    )
    if changed.status != AMO_RECEIVED:
        if order_type in STOPS and not triggered:
            changed.status = TRIGGER_PENDING
            if market.last is not None:
                _check_trigger(changed, market.last, market.currency)
        elif order_type not in STOPS:
            changed.status = OPEN
    changed.modifications += 1
    ticket.__dict__.update(changed.__dict__)
    if ticket.status != AMO_RECEIVED:
        _match(ticket, market, taker=True)


def cancel(ticket: Ticket) -> None:
    if not ticket.live:
        raise Refused(f"This order is {ticket.status.lower()} and can't be cancelled.")
    ticket.status, ticket.message = CANCELLED, None


def no_price(symbol: str, stale_at: datetime | None = None) -> str:
    if stale_at is not None:
        return (
            f"The last price for {symbol} is from {stale_at.astimezone(IST):%H:%M:%S} IST, too old to fill at while "
            "its market is open. Check that its data stream is running, or wait for its next tick."
        )
    return (
        f"No price for {symbol} today yet. The paper broker fills at the live bid, ask or last traded price "
        "from the data stream: add this instrument to a data stream first, or wait for its next tick. A price "
        "that went stale while the market is open isn't used either."
    )


def _go_live(ticket: Ticket, market: Market) -> None:
    ticket.session_date = market.today
    ticket.status = TRIGGER_PENDING if ticket.order_type in STOPS else OPEN
    ticket.message = None
    _match(ticket, market, taker=True)
    if ticket.validity == "IOC" and ticket.live:
        ticket.status, ticket.message = CANCELLED, IOC_UNFILLED


def _check_trigger(ticket: Ticket, last: Decimal, currency: str = "₹") -> None:
    trigger = ticket.trigger_price or Decimal(0)
    shown, now = rupees(trigger, currency), rupees(last, currency)
    if ticket.buy and trigger <= last:
        raise Refused(f"The trigger price {shown} of a stop-loss buy must be above the last price {now}.")
    if not ticket.buy and trigger >= last:
        raise Refused(f"The trigger price {shown} of a stop-loss sell must be below the last price {now}.")


def _expired(ticket: Ticket, market: Market) -> bool:
    if ticket.session_date is None or market.good_till_cancelled:
        return False
    if market.today > ticket.session_date:
        return True
    if market.today < ticket.session_date or market.open:
        return False
    return market.next_open is None or market.next_open.astimezone(IST).date() > ticket.session_date


def _match(ticket: Ticket, market: Market, *, taker: bool) -> None:
    last = market.last
    if last is None or not market.open:
        return
    head = "Filled"
    if ticket.status == TRIGGER_PENDING:
        if not _crossed(ticket.buy, last, ticket.trigger_price, stop=True):
            return
        ticket.triggered_at = market.now
        ticket.status = OPEN
        taker = True
        head = f"Triggered at {last_said(market)}; filled"
    if ticket.status != OPEN:
        return
    price, said = touch(market, ticket.buy)
    if price is None:
        return
    if ticket.order_type in AT_MARKET:
        _fill(ticket, price, market.now, f"{head} at {said}.")
    elif _crossed(ticket.buy, price, ticket.price, stop=False):
        limit = rupees(ticket.price or price, market.currency)
        if taker or ticket.price is None:
            _fill(ticket, price, market.now, f"{head} at {said}, inside the limit {limit}.")
        else:
            _fill(ticket, ticket.price, market.now, f"{head} at its limit {limit}: {said} reached it.")


def _crossed(buy: bool, last: Decimal, level: Decimal | None, *, stop: bool) -> bool:
    if level is None:
        return False
    if stop:
        return last >= level if buy else last <= level
    return last <= level if buy else last >= level


def _fill(ticket: Ticket, price: Decimal, at: datetime, message: str) -> None:
    ticket.status = COMPLETE
    ticket.filled_qty = ticket.quantity
    ticket.average_price = price
    ticket.filled_at = at
    ticket.message = message


def _reject(ticket: Ticket, message: str) -> None:
    ticket.status, ticket.message = REJECTED, message
