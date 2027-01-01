from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from core.messaging.messaging import UPDATES_NEW
from core.scheduling.market_calendar import IST

from ..config.manager import ALERT_COOLDOWN, CATEGORY
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import EXIT_SIDE, OPEN_STATES, STOP
from ..models.values import as_float, iso_ms, plural

log = logging.getLogger("volrix.legs")


class RecoveryMixin:
    def restore(
        self, snapshots: list[dict[str, Any]], orders: dict[str, dict[str, Any]] | None = None
    ) -> int:
        restored = 0
        self.calendar_since_ms = self.clock()
        for data in snapshots:
            try:
                leg = Leg.from_snapshot(data)
            except (KeyError, TypeError, ValueError):
                log.exception("Couldn't restore leg %s", data.get("uid"))
                continue
            if leg.final and any(account.account_id < 1 for account in leg.accounts):
                log.warning("Dropped leg %s: it was on account 0, which no longer exists", leg.uid)
                self.unmanaged.add(leg.uid)
                if self.on_forget is not None:
                    self.on_forget(leg.uid)
                continue
            self.legs[leg.uid] = leg
            mark = as_float(data.get("mark"))
            if mark is not None and mark > 0:
                self.saved_marks[leg.instrument] = mark
            self._track_latest(leg)
            self._reindex(leg)
            for account in leg.accounts:
                for order in account.entries():
                    if order.hedge and order.scheduled:
                        self.hedge_waits[order.intent_id] = (
                            leg.uid,
                            account.account_id,
                            order.hedge,
                            int(order.hedge_after_ms or 0),
                        )
            restored += 1
        states = []
        for intent_id, parent in (orders or {}).items():
            parent = dict(parent or {})
            parent.setdefault("intent_id", intent_id)
            states.append(parent)
        known = {parent["intent_id"] for parent in states}
        unconfirmed = [
            (leg, account, order)
            for leg in self.legs.values()
            for account in leg.accounts
            for order in account.orders
            if not order.final and not order.scheduled and order.intent_id not in known
        ]
        self.engine_orders = known
        for parent in states:
            self._apply_parent(parent)
        self.engine_orders = set()
        for leg, account, order in unconfirmed:
            if not order.final and not order.scheduled:
                self._resend(leg, account, order)
        self._roll_closes(self.clock())
        self._note_marks(self.clock())
        if self.limits:
            self._check_limits(self.clock())
        self._after()
        return restored

    def _resend(self, leg: Leg, account: LegAccount, order: LegOrder) -> None:
        if order.kind == "entry":
            order.stale = True
            if self._halted(account.account_id) is not None:
                # The cancel goes first, so an engine that never got this entry refuses it instead of sending it.
                order.cancel = order.cancel or "kill"
                self._send_cancel(account, order)
                self._dispatch(leg, account, order)
                return
        if order.kind == "exit" and not order.cancel and self._limit_holds(leg, account, self.clock()):
            # It may be live at the broker, so it stays as sent; the same order is offered again once it may go out.
            order.resend = True
            return
        if order.kind == STOP and not order.cancel and leg.state in OPEN_STATES:
            target = self._stop_target(leg, account)
            if target is not None:
                want = (float(target[0]), None if target[1] is None else float(target[1]))
                if (order.want_trigger, order.want_price) != want:
                    order.modify_at_ms = self.clock()
                order.trigger_price, order.price = want
                order.want_trigger, order.want_price = want
        created_at = iso_ms(self.clock()) if order.kind in EXIT_SIDE else None
        self._dispatch(leg, account, order, None, created_at)
        if order.cancel:
            self._send_cancel(account, order)

    def _unknown_order(self, uid: str, parent: dict[str, Any]) -> None:
        if uid in self.unknown or uid in self.unmanaged or not self._made_today(parent.get("created_at")):
            return
        self.unknown.add(uid)
        intent_id = str(parent.get("intent_id") or "")
        account_id = parent.get("account_id")
        filled = int(parent.get("filled_qty") or 0)
        unit = str(parent.get("quantity_unit") or "lots")
        status = str(parent.get("status") or "unknown")
        what = (
            f"{parent.get('side') or '?'} {plural(int(parent.get('quantity') or 0), unit)} of "
            f"{parent.get('instrument_name') or parent.get('instrument') or '?'}"
        )
        if parent.get("final") and not filled:
            log.warning(
                "Order %s names leg %s, which the leg handler doesn't know; it ended %s with nothing filled",
                intent_id,
                uid,
                status,
            )
            return
        log.error("Order %s names leg %s, which the leg handler doesn't know (%s, %s)", intent_id, uid, what, status)
        held = f", {plural(filled, unit)} filled" if filled else ""
        payload = {
            "level": "critical",
            "category": CATEGORY,
            "title": f"Account {account_id}: an order for a leg the leg handler doesn't know",
            "message": (
                f"The engine has order {intent_id} in Account {account_id} ({what}, {status}{held}) for leg "
                f"{uid}, which the leg handler doesn't know. Most likely the leg handler stopped right after "
                "sending the entry and before it recorded the leg, so no stop, target or exit watches this "
                f"order or its position, and nothing was done about it. Check Account {account_id} at the "
                "broker: an order still open can be cancelled there or from Orders; a filled position has to "
                "be closed there or by hand."
            ),
            "dedupe_key": f"leg:{uid}:unknown",
            "cooldown": ALERT_COOLDOWN,
            "at": iso_ms(self.clock()),
        }
        if isinstance(account_id, int):
            payload["account_id"] = account_id
        self.publish(UPDATES_NEW, payload, f"u:{uuid.uuid4().hex}")

    def _made_today(self, created_at: Any) -> bool:
        try:
            made = datetime.fromisoformat(str(created_at))
        except ValueError:
            return True
        if made.tzinfo is None:
            made = made.replace(tzinfo=UTC)
        today = datetime.fromtimestamp(self.clock() / 1000, IST).date()
        return made.astimezone(IST).date() == today
