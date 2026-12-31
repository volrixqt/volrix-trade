from __future__ import annotations

from typing import Any

from brokers.shared.base import BrokerReply, failure
from brokers.shared.orders import BrokerOrder
from core.trading.orders import ENGINE_RESTARTED, Status, fill_delta, is_final

from ..models.account import Account
from ..models.orders import Child, Parent
from .constants import REJECTED, UNCONFIRMED


def book_error(broker: str | None, row: BrokerOrder) -> dict[str, Any]:
    if broker and row.message:
        return failure(REJECTED, BrokerReply(broker, message=row.message))
    return failure(REJECTED)


def newest_by_tag(book: list[BrokerOrder]) -> dict[str, BrokerOrder]:
    out: dict[str, BrokerOrder] = {}
    for row in book:
        if not row.client_id:
            continue
        held = out.get(row.client_id)
        if held is None or _later(row, held):
            out[row.client_id] = row
    return out


def _later(row: BrokerOrder, held: BrokerOrder) -> bool:
    new, old = row.exchange_at or row.placed_at, held.exchange_at or held.placed_at
    if new is None or old is None:
        return old is None
    try:
        return new >= old
    except TypeError:
        return True


class ReconcileMixin:
    def reconcile(self, account: Account, book: list[BrokerOrder]) -> None:
        by_id = {row.broker_order_id: row for row in book}
        by_tag = newest_by_tag(book)
        tag = getattr(account.adapter, "book_tag", None) or str
        tag_first = getattr(account.adapter, "matches_by_tag", False)
        now = self.clock.now()
        for child in list(account.tracked.values()):
            parent = self.parents.get(child.intent_id)
            if parent is None:
                account.tracked.pop(child.client_id, None)
                continue
            by_ours = by_tag.get(tag(child.client_id))
            by_order = by_id.get(child.broker_order_id) if child.broker_order_id else None
            row = (by_ours or by_order) if tag_first else (by_order or by_ours)
            if row is not None:
                found_late = child.unconfirmed_day is not None
                first_seen = child.broker_order_id is None
                if found_late:
                    child.reason = None
                if (child.error or {}).get("kind") == UNCONFIRMED:
                    child.error = None
                self._apply_row(account, parent, child, row, now)
                if found_late:
                    self._found_late(account, parent, child)
                elif first_seen and parent.cancel_requested and not is_final(child.status) and not child.cancelling:
                    self._spawn(self._cancel_child(parent, child), f"cancel {child.client_id}")
            elif child.recovering:
                if now - child.uncertain_since <= self.uncertain_timeout:
                    continue
                parent.children.remove(child)
                child.status = Status.REJECTED
                account.tracked.pop(child.client_id, None)
                if not parent.stop_reason:
                    parent.stop_reason = "The engine restarted before all of this order was sent."
                    parent.stop_error = failure(ENGINE_RESTARTED)
                self._update_parent(parent)
                continue
            elif (
                child.broker_order_id is None
                and child.uncertain_since is not None
                and now - child.uncertain_since > self.uncertain_timeout
            ):
                self._still_unconfirmed(account, parent, child)
            elif child.broker_order_id is not None:
                self._gone_from_book(account, parent, child)
            if is_final(child.status):
                account.tracked.pop(child.client_id, None)

    def _apply_row(
        self, account: Account, parent: Parent, child: Child, row: BrokerOrder, now: float
    ) -> None:
        filled_before = child.filled_qty
        child.seen_at = now
        fill = self._apply(child, row, parent.multiplier, parent.broker)
        if fill is not False:
            self._child_changed(parent, child, fill or None)
        if child.filled_qty > filled_before and account.needs_trade_book:
            child.trade_checks = 0
            account.trades_due[child.client_id] = child
        self._confirm_modify(parent, child, row, now)

    @staticmethod
    def _apply(child: Child, row: BrokerOrder, multiplier: int, broker: str | None = None):
        m = max(multiplier, 1)
        if row.filled_qty // m < child.filled_qty:
            return False
        if is_final(child.status) and not is_final(row.status):
            return False
        before = (
            child.status,
            child.filled_qty,
            child.pending_qty,
            child.cancelled_qty,
            child.average_price,
            child.broker_order_id,
            child.exchange_order_id,
            child.broker_status,
            child.reason,
        )
        old_filled, old_avg = child.filled_qty, child.average_price
        child.recovering = False
        child.uncertain_since = None
        child.broker_order_id = row.broker_order_id or child.broker_order_id
        child.status = row.status
        child.filled_qty = row.filled_qty // m
        child.pending_qty = row.pending_qty // m
        child.cancelled_qty = row.cancelled_qty // m
        child.average_price = row.average_price
        child.exchange_order_id = row.exchange_order_id or child.exchange_order_id
        child.broker_status = row.broker_status
        child.exchange_at = row.exchange_at or child.exchange_at
        child.placed_at = child.placed_at or row.placed_at
        if row.message or (child.reason and child.reason.startswith("No confirmation")):
            child.reason = row.message
            child.error = book_error(broker, row) if child.status == Status.REJECTED else None
        after = (
            child.status,
            child.filled_qty,
            child.pending_qty,
            child.cancelled_qty,
            child.average_price,
            child.broker_order_id,
            child.exchange_order_id,
            child.broker_status,
            child.reason,
        )
        if after == before:
            return False
        return fill_delta(old_filled, old_avg, child.filled_qty, child.average_price)
