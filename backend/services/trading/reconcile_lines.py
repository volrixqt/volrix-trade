from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal

from brokers.delta.orders import HISTORY_PAGE as DELTA_HISTORY
from brokers.shared.base import IST

from ...schemas.reconcile import CheckOut, Holding, LegHoldingOut, OurOrderOut, PairOut, SideOut
from .reconcile_values import instant, text

HISTORY_CAPS = {"delta": DELTA_HISTORY}
FINAL = frozenset({"EXECUTED", "CANCELLED", "REJECTED"})


@dataclass
class Fills:
    qty: int = 0
    value: Decimal = Decimal(0)
    priced: bool = True

    def add(self, qty: int, price: Decimal | None) -> None:
        if qty <= 0:
            return
        self.qty += qty
        if price is None:
            self.priced = False
        else:
            self.value += price * qty

    def avg(self) -> Decimal | None:
        if self.qty <= 0 or not self.priced:
            return None
        return self.value / self.qty


@dataclass
class Book:
    buy: Fills = field(default_factory=Fills)
    sell: Fills = field(default_factory=Fills)

    def add(self, side: str | None, qty: int, price: Decimal | None) -> None:
        (self.buy if (side or "").upper() == "BUY" else self.sell).add(qty, price)

    def net(self) -> int:
        return self.buy.qty - self.sell.qty

    def out(self) -> SideOut:
        return SideOut(
            net_qty=self.net(),
            buy_qty=self.buy.qty,
            sell_qty=self.sell.qty,
            buy_avg=text(self.buy.avg()),
            sell_avg=text(self.sell.avg()),
        )


@dataclass
class Line:
    key: str
    product: str | None
    instrument_key: str | None = None
    name: str | None = None
    currency: str = "INR"
    units: set[str] = field(default_factory=set)
    tick: Decimal | None = None
    lot_size: int | None = None
    position: dict | None = None
    ours: Book = field(default_factory=Book)
    book: Book = field(default_factory=Book)
    pairs: list[PairOut] = field(default_factory=list)
    legs: int | None = None
    holdings: list[LegHoldingOut] = field(default_factory=list)
    holding: Holding | None = None
    extra: list[CheckOut] = field(default_factory=list)


@dataclass
class History:
    capped: bool = False
    cap: int = 0
    placed: datetime | None = None
    updated: datetime | None = None

    def beyond(self, mine: OurOrderOut) -> bool:
        if not self.capped:
            return False
        placed, updated = instant(mine.placed_at), instant(mine.exchange_at)
        if placed is not None and placed.tzinfo is not None and self.placed is not None and placed < self.placed:
            return True
        return (
            mine.status in FINAL
            and updated is not None
            and updated.tzinfo is not None
            and self.updated is not None
            and updated < self.updated
        )

    def covers(self, day: date) -> bool:
        if not self.capped or self.placed is None:
            return True
        return self.placed <= datetime.combine(day, time(0), IST)


def history_of(broker: str, orders: list[dict]) -> History:
    cap = HISTORY_CAPS.get(broker)
    final = [row for row in orders if str(row.get("status") or "") in FINAL]
    if cap is None or len(final) < cap:
        return History()

    def oldest(name: str) -> datetime | None:
        return min(
            (seen for row in final if (seen := instant(row.get(name))) and seen.tzinfo),
            default=None,
        )

    return History(capped=True, cap=cap, placed=oldest("placed_at"), updated=oldest("exchange_at"))
