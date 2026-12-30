from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from brokers.shared.base import IST, failure
from core.trading.orders import Status, is_final

from ..models.account import Account
from ..models.orders import Child, Parent
from .constants import DAY_OVER, LEG_INTENT_PREFIX, UNCONFIRMED, UNREACHABLE

AFTER_MARKET_DAYS = 7


def never_reached(child: Child) -> dict[str, Any]:
    return {"kind": UNREACHABLE, "broker": (child.error or {}).get("broker")}


def placed_day(parent: Parent, today: date) -> date:
    try:
        return datetime.fromisoformat(str(parent.request.created_at)).astimezone(IST).date()
    except (TypeError, ValueError):
        return today


class UnconfirmedMixin:
    def _still_unconfirmed(self, account: Account, parent: Parent, child: Child) -> None:
        name = self.capabilities[account.broker].name
        what = f"{parent.instrument_name or parent.request.instrument} {parent.request.side}, child {child.seq}"
        if child.unconfirmed_day is None:
            child.unconfirmed_day = placed_day(parent, self.today())
            child.reason = (
                f"{name} hasn't confirmed this order and it isn't in its order book yet; "
                "it may still be there, so Volrix keeps looking for it."
            )
            child.error = {"kind": UNCONFIRMED, "broker": (child.error or {}).get("broker")}
            self._child_changed(parent, child)
            self._update_parent(parent, force=True)
            self._alert(
                account.id,
                "warning",
                "unconfirmed",
                f"{name}: order not confirmed",
                f"{what} ({parent.intent_id}): {name} didn't answer the placement and the order isn't in its "
                f"order book. It stays pending while Volrix keeps looking, until the end of the day. Check "
                f"{name}'s order book before placing it again.",
                key=f"engine:unconfirmed:{child.client_id}",
                cooldown=24 * 3600.0,
                category="orders",
            )
        elif self.today() > child.unconfirmed_day:
            child.status = Status.REJECTED
            child.pending_qty = 0
            child.reason = f"Not in {name}'s order book by the end of the day: {name} never received it."
            child.error = never_reached(child)
            self._child_changed(parent, child)
            self._alert(
                account.id,
                "warning",
                "unconfirmed",
                f"{name}: order never reached the broker",
                f"{what} ({parent.intent_id}): not in {name}'s order book by the end of the day. Marked "
                "rejected.",
                key=f"engine:unconfirmed-end:{child.client_id}",
                cooldown=24 * 3600.0,
                category="orders",
            )

    def _gone_from_book(self, account: Account, parent: Parent, child: Child) -> None:
        if (parent.segment or "").startswith("DELTA"):
            return
        if hasattr(account.adapter, "orders_by_id") and not child.lookup_missed:
            return
        kept = timedelta(days=AFTER_MARKET_DAYS if parent.request.after_market else 0)
        placed = placed_day(parent, self.today())
        if self.today() <= placed + kept:
            return
        name = self.capabilities[account.broker].name
        gone = f"Placed on {placed} and no longer in {name}'s order book; Volrix didn't see how it ended."
        by_leg = parent.intent_id.startswith(LEG_INTENT_PREFIX)
        if not by_leg:
            child.status = Status.CANCELLED
            child.cancelled_qty += child.pending_qty
            child.pending_qty = 0
            child.reason = gone
            child.error = failure(DAY_OVER)
            self._child_changed(parent, child)
        self._alert(
            account.id,
            "warning",
            "day_over",
            f"{name}: check an order from {placed}",
            f"{parent.instrument_name or parent.request.instrument} {parent.request.side} ({parent.intent_id}, "
            f"order {child.broker_order_id}): {gone} Check the position at {name}"
            + (", then settle the leg from Positions." if by_leg else "."),
            key=f"engine:day-over:{child.client_id}",
            cooldown=24 * 3600.0,
            category="orders",
        )

    def _found_late(self, account: Account, parent: Parent, child: Child) -> None:
        name = self.capabilities[account.broker].name
        child.unconfirmed_day = None
        self._update_parent(parent, force=True)
        self._alert(
            account.id,
            "warning",
            "unconfirmed",
            f"{name}: unconfirmed order found",
            f"{parent.instrument_name or parent.request.instrument} {parent.request.side}, child {child.seq} "
            f"({parent.intent_id}): found in {name}'s order book as {child.status} (order "
            f"{child.broker_order_id}).",
            key=f"engine:found:{child.client_id}",
            cooldown=24 * 3600.0,
            category="orders",
        )
        if parent.cancel_requested and not is_final(child.status) and not child.cancelling:
            self._spawn(self._cancel_child(parent, child), f"cancel {child.client_id}")

    def not_placed(self, intent_id: str) -> bool:
        parent = self.parents.get(intent_id)
        if parent is None or parent.final:
            return False
        name = self.capabilities[parent.broker].name if parent.broker in self.capabilities else "the broker"
        marked = []
        for child in parent.children:
            if child.unconfirmed_day is None or child.broker_order_id or is_final(child.status):
                continue
            child.unconfirmed_day = None
            child.status = Status.REJECTED
            child.pending_qty = 0
            child.reason = f"Marked by hand as not in {name}'s order book."
            child.error = never_reached(child)
            account = self.accounts.get(child.account_id)
            if account is not None:
                account.tracked.pop(child.client_id, None)
            self._child_changed(parent, child)
            marked.append(child.seq)
        if not marked:
            self.note(
                parent,
                "Not at the broker: no part of this order is unconfirmed, so nothing was changed.",
                kind="unconfirmed",
                status="REFUSED",
            )
            return False
        self.note(
            parent,
            f"Marked by hand as not at {name}: child {', '.join(map(str, marked))} rejected; Volrix stops "
            "looking for it.",
            kind="unconfirmed",
            status="NOT_PLACED",
        )
        return True
