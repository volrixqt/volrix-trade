from __future__ import annotations

import logging
from typing import Any

from core.messaging.messaging import LEG_EVENT

from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import DONE, OPEN_STATES, WT
from ..models.values import iso_ms, money, plural, whole
from . import risk

log = logging.getLogger("volrix.legs")


class AccountsMixin:
    def _stop_account(
        self, strategy_id: str, account_id: int, squareoff: bool, reason: str, ref: str
    ) -> None:
        self.outbox.append(
            (
                LEG_EVENT.format(strategy_id=strategy_id),
                {
                    "type": "account_stop",
                    "kind": "account_stop",
                    "strategy_id": strategy_id,
                    "account_id": account_id,
                    "squareoff": squareoff,
                    "reason": reason,
                    "ref": ref,
                    "at": iso_ms(self.clock()),
                },
                f"as:{ref}",
            )
        )
        if not squareoff:
            return
        for leg in list(self.legs.values()):
            if leg.strategy_id != strategy_id:
                continue
            account = next((a for a in leg.accounts if a.account_id == account_id), None)
            if account is None or (account.held == 0 and not account.busy):
                continue
            try:
                self._account_exit(leg, account, f"{self._who(account)}: squared off after an entry failed")
            except Exception:
                log.exception("Leg %s %s: square-off of account %s failed", leg.uid, leg.label, account_id)

    def _op_stop_account(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        if not strategy_id:
            raise LegError("Give the strategy_id whose account is stopped.")
        account_id = whole(request.get("account_id"), "account_id", 1)
        squareoff = request.get("squareoff") is True
        reason = str(request.get("reason") or "stopped by the kill switch")[:200]
        touched = []
        failed = []
        for leg in self._strategy_legs(strategy_id):
            try:
                if self._account_off(leg, account_id, squareoff, reason):
                    touched.append(leg)
            except Exception:
                log.exception("Leg %s %s: stopping account %s failed", leg.uid, leg.label, account_id)
                failed.append(leg.uid)
        return {"ok": True, "legs": touched, "failed": failed}

    def _account_off(self, leg: Leg, account_id: int, squareoff: bool, reason: str) -> bool:
        who = f"Account {account_id}"
        listed = leg.execution.get("accounts") or []
        kept = [
            item for item in listed if not (isinstance(item, dict) and item.get("account_id") == account_id)
        ]
        dropped = len(kept) != len(listed)
        if dropped:
            leg.execution["accounts"] = kept
        if leg.state == WT:
            if not dropped:
                return False
            if not kept:
                self._exit(
                    leg,
                    reason="manual",
                    remark=f"{who} was {reason}, and no account is left to enter",
                    lead=f"{who} was {reason}",
                )
            else:
                self._emit(leg, "account", f"{who} was {reason}: the waiting leg won't enter it.")
            return True
        account = leg.account(account_id)
        if account is None:
            if dropped and leg.state == DONE:
                self._emit(leg, "note", f"{who} was {reason}: a re-entry of this leg won't enter it.")
            return dropped
        notes = []
        cancelled = 0
        for order in account.entries():
            if order.final:
                continue
            if order.cancel in ("market", "cut"):
                order.cancel = "kill"
                cancelled += 1
                continue
            if order.cancel:
                continue
            self.hedge_waits.pop(order.intent_id, None)
            self._cancel(leg, account, order, "kill")
            cancelled += 1
        if cancelled:
            notes.append(f"cancelled {plural(cancelled, 'entry orders')} not filled yet")
            if account.entered == 0:
                account.error = f"{who} was {reason} before its entry filled."
        if squareoff and not account.closed_out and (account.held > 0 or account.busy):
            lead = f"{who} was {reason}" + (f"; {notes[0]}" if notes else "")
            self._account_exit(leg, account, lead)
            return True
        if not notes and not dropped:
            return False
        text = f"{who} was {reason}"
        if notes:
            text += "; " + "; ".join(notes)
        if leg.state in OPEN_STATES and account.held > 0:
            text += "; what it holds stays, watched by the stop-loss and target"
        self._emit(leg, "account", text + ".")
        self._check_entry_failure(leg)
        self._check_attention(leg)
        return True

    def _who(self, account: LegAccount) -> str:
        return f"Account {account.account_id}"

    def _account(self, leg: Leg, request: dict[str, Any]) -> LegAccount:
        account_id = whole(request.get("account_id"), "account_id", 0)
        if leg.state == WT or not leg.accounts:
            raise LegError(f"{leg.label} hasn't entered yet.")
        account = leg.account(account_id)
        if account is None:
            raise LegError(f"Account {account_id} isn't part of this leg.")
        return account

    def _no_accounts_left(self, leg: Leg, account: LegAccount | None = None) -> None:
        if leg.state == DONE:
            return
        if all(a.closed_out or (a.entered == 0 and not a.busy) for a in leg.accounts):
            if self._by_fill(leg):
                outs = [a for a in leg.accounts if a.level_out]
                hand = account is not None and account.closed_out and not account.level_out
                if outs and not hand:
                    last = account if account is not None and account.level_out else None
                    if last is None:
                        last = max(outs, key=lambda a: a.levels.get("exit_at_ms") or 0)
                    self._fill_close(leg, last)
                    return
            entered = [a for a in leg.accounts if a.entered > 0]
            if entered and all(a.stopped for a in entered):
                self._stop_close(leg)
                return
            if account is not None and self._closed_by_limit(account):
                remark = "Closed because the account hit its max loss or target"
                self._exit(leg, reason="squareoff", remark=remark, lead=remark)
                return
            if any(a.stopped for a in leg.accounts):
                remark = "Every account was closed by its stop order or by hand"
            elif any(a.taken_over for a in leg.accounts):
                remark = "Every account was closed by an exit order taken over from the engine"
            elif any(self._closed_by_limit(a) for a in leg.accounts):
                remark = "The last account was closed by hand; its max loss or target had closed another"
            else:
                remark = "Every account was closed by hand"
            self._exit(leg, reason="manual", remark=remark, lead=remark)

    def _op_account_exit(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        account = self._account(leg, request)
        if account.held == 0 and not account.busy:
            raise LegError(f"{self._who(account)} holds nothing in {leg.label}.")
        self._by_hand(account)
        self._account_exit(leg, account, f"{self._who(account)}: exit requested by hand")
        return {"ok": True, "leg": leg}

    def _account_exit(self, leg: Leg, account: LegAccount, lead: str) -> None:
        retry_partial = account.exit_failed and leg.state != DONE and not account.closed_out
        account.exit_failed = False
        account.error = None
        account.exit_tries = 0
        account.stop_retry_at_ms = None
        account.exit_due_ms = None
        for order in account.exits():
            if order.scheduled:
                self._cancel(leg, account, order, "manual")
        if not retry_partial:
            account.closed_out = True
            for order in account.entries():
                self._cancel(leg, account, order, "exit")
        sent = self._reconcile(leg, account)
        message = lead
        if sent:
            message += f"; sent an exit for {plural(sent, leg.unit)}"
        elif self._stop_cancelling(account):
            message += "; cancelling its stop order first, and the exit goes out once the cancel is final"
        elif account.live_stops():
            message += "; its stop order is already the exit"
        else:
            message += "; an exit is already pending"
        self._emit(leg, "account", message + ".")
        self._check_attention(leg)
        self._no_accounts_left(leg, account)

    def _op_account_retry(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        account = self._account(leg, request)
        if leg.state not in OPEN_STATES:
            raise LegError(f"{leg.label} isn't open, so its entry can't be retried.")
        halted = self._halted(account.account_id)
        if halted is not None:
            raise LegError(f"{self._halted_text(halted)}.")
        if account.stopped:
            raise LegError(f"{self._who(account)} was closed by its stop order in {leg.label}.")
        if account.level_out:
            rule = "stop-loss" if account.levels.get("exit_reason") == "sl" else "target"
            raise LegError(
                f"{self._who(account)} left {leg.label} at its own {rule}, so the leg doesn't enter it again."
            )
        if account.closed_out:
            raise LegError(f"{self._who(account)} was closed by hand in {leg.label}.")
        waiting = [o for o in account.entries() if o.scheduled]
        missing = self._entry_missing(leg, account) + sum(o.pending for o in waiting)
        if missing <= 0:
            raise LegError(f"Nothing is missing in {self._who(account)}.")
        for order in waiting:
            self._cancel(leg, account, order, "manual")
        account.error = None
        account.entry_tries = 0
        leg.counters["e"] += 1
        self._send(leg, account, "entry", missing, leg.counters["e"], self.last(leg.instrument))
        self._emit(leg, "account", f"{self._who(account)}: entry retried for {plural(missing, leg.unit)}.")
        return {"ok": True, "leg": leg}

    def _op_account_flat(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        account = self._account(leg, request)
        price = None
        if request.get("price") is not None:
            price = risk.number(request.get("price"))
            if price is None or price <= 0:
                raise LegError("The price must be a positive number.")
        self._by_hand(account)
        for order in account.orders:
            self._cancel(leg, account, order, "flat")
        account.stop_retry_at_ms = None
        account.exit_due_ms = None
        held = account.held
        account.flat_lots = account.flat + held
        account.flat_at = iso_ms(self.clock())
        account.flat_mark = price if price is not None else self._mark(leg.instrument)
        if price is not None:
            account.flat_price = price
        account.closed_out = True
        account.exit_failed = False
        account.error = None
        priced = f" at {money(price)}" if price is not None else ""
        self._emit(
            leg, "account", f"{self._who(account)}: marked flat by hand ({plural(held, leg.unit)}{priced})."
        )
        self._check_attention(leg)
        self._no_accounts_left(leg, account)
        return {"ok": True, "leg": leg}
