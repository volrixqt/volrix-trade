from __future__ import annotations

import re
from typing import Any

from core.trading.orders import ENGINE_RESTARTED

from ..config.manager import ACCOUNT_STOPS, CHASE_EVERY_MS, PENDING_NOTE_MS, STALE_MS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import DONE, EXIT_SIDE, OPEN_STATES, SCHEDULED, STOP, WT
from ..models.values import as_float, iso_ms, money, ms_of, plural, seconds
from . import risk

ADOPTABLE = re.compile(r"([ex])([0-9]+)")


class OrderEventsMixin:
    def on_order_event(self, payload: dict[str, Any]) -> bool:
        if payload.get("type") != "parent":
            return False
        handled = self._apply_parent(payload.get("parent") or {})
        self._after()
        return handled

    def _apply_parent(self, parent: dict[str, Any]) -> bool:
        intent_id = str(parent.get("intent_id") or "")
        if not intent_id.startswith("lg."):
            return False
        parts = intent_id.split(".")
        if len(parts) != 4:
            return False
        leg = self.legs.get(parts[1])
        if leg is None:
            self._unknown_order(parts[1], parent)
            return False
        found = leg.order(intent_id)
        if found is None:
            found = self._adopt(leg, parts, parent)
            if found is None:
                return False
        account, order = found
        version = int(parent.get("version") or 0)
        if version and version <= order.version:
            return False
        resized = self._resize(leg, account, order, int(parent.get("quantity") or 0))
        before = order.state()
        entered_before, exited_before = account.entered, account.exited
        phase_before = leg.phase
        final_before = leg.final
        if order.final and not order.sent_at and not parent.get("final"):
            order.final = False
            order.cancel = order.cancel or "dropped"
            self._send_cancel(account, order)
        order.version = version or order.version
        order.status = str(parent.get("status") or order.status)
        order.final = bool(parent.get("final")) or order.final
        order.filled = max(order.filled, min(int(parent.get("filled_qty") or 0), order.lots))
        average = as_float(parent.get("average_price"))
        if average is not None:
            order.average_price = average
        if "reason" in parent:
            order.reason = parent.get("reason")
        if "error" in parent:
            order.error = parent.get("error") if isinstance(parent.get("error"), dict) else None
        if order.status != SCHEDULED:
            order.send_at_ms = None
            order.sent_at = order.sent_at or iso_ms(self.clock())
        price = as_float(parent.get("price"))
        if price is not None and order.order_type in ("LIMIT", "SL"):
            order.price = price
        trigger = as_float(parent.get("trigger_price"))
        if trigger is not None and order.kind == STOP:
            order.trigger_price = trigger
        if order.kind == STOP and not order.placed:
            planned = max(int(parent.get("children_planned") or 1), 1)
            ids = parent.get("broker_order_ids") or []
            order.placed = len(ids) >= planned or bool(parent.get("broker_status"))
        order.updated_at = parent.get("updated_at") or iso_ms(self.clock())
        if (order.filled, order.final) != (before[2], before[1]):
            self.position_moved[(account.account_id, leg.instrument)] = self.clock()
        if order.kind != STOP:
            self._taken_out(leg, account)
        if order.state() == before and not resized:
            return True
        self._order_changed(leg, account, order, entered_before, exited_before, phase_before, final_before)
        if self.hedge_waits and order.kind == "entry" and leg.side == "buy":
            self._release_hedged(leg.uid)
        return True

    def _adopt(
        self, leg: Leg, parts: list[str], parent: dict[str, Any]
    ) -> tuple[LegAccount, LegOrder] | None:
        match = ADOPTABLE.fullmatch(parts[2])
        if match is None or not parts[3].isdigit():
            return None
        kind = "entry" if match[1] == "e" else "exit"
        lots = int(parent.get("quantity") or 0)
        if lots <= 0:
            return None
        waited = False
        account = leg.account(int(parts[3]))
        if account is None:
            if kind != "entry" or leg.state != WT:
                return None
            price = as_float(parent.get("reference_price"))
            if price is None:
                price = as_float(parent.get("price"))
            if not self._entered_unrecorded(leg, price, parent.get("created_at")):
                return None
            account = leg.account(int(parts[3]))
            if account is None:
                return None
            waited = True
        now = self.clock()
        order = LegOrder(
            intent_id=str(parent["intent_id"]),
            kind=kind,
            side=str(parent.get("side") or (leg.entry_side if kind == "entry" else leg.exit_side)),
            lots=lots,
            order_type=str(parent.get("order_type") or "MARKET"),
            price=as_float(parent.get("price")),
            reference_price=as_float(parent.get("reference_price")),
            sent_at=parent.get("created_at") or iso_ms(now),
            updated_at=iso_ms(now),
            adopted=True,
        )
        self._adopted_style(leg, account, order, now)
        if kind == "entry" and not account.orders:
            account.error = None
        account.orders.append(order)
        leg.counters[match[1]] = max(leg.counters.get(match[1], 0), int(match[2]))
        self._raise_exit_goal(leg, account, order)
        self._emit(
            leg,
            "note",
            f"{self._who(account)}: took over {kind} order {order.intent_id} for {plural(lots, leg.unit)}, "
            "which the engine has but the leg handler hadn't recorded (it stopped right after sending it).",
        )
        if waited:
            self._enter_unsent(leg, int(match[2]), parent.get("created_at"))
        return account, order

    def _adopted_style(self, leg: Leg, account: LegAccount, order: LegOrder, now: int) -> None:
        style = self._style(leg, order.kind, account)
        after = style["not_filled"]["after"]
        chased = order.order_type == "LIMIT" and style["type"] != "LIMIT"
        if self._protected(leg) and (order.order_type == "MARKET" or chased):
            order.protection = self._market_protection(leg)
            order.timeout_at_ms = now + CHASE_EVERY_MS
            if chased:
                order.band = order.price
            elif order.reference_price:
                order.band = float(
                    risk.limit_price(order.side, order.reference_price, order.protection, "%", leg.tick_size)
                )
        elif order.order_type == "LIMIT" and after > 0:
            order.timeout_at_ms = now + int(after * 1000)

    @staticmethod
    def _raise_exit_goal(leg: Leg, account: LegAccount, order: LegOrder) -> None:
        if order.kind == "exit" and leg.state != DONE and not account.closed_out:
            account.exit_goal = max(account.exit_goal, account.exit_fills + account.pending_exit)

    def _resize(self, leg: Leg, account: LegAccount, order: LegOrder, quantity: int) -> bool:
        if order.version or order.kind not in ("entry", "exit") or quantity <= 0 or quantity == order.lots:
            return False
        asked = order.lots
        order.lots = quantity
        order.adopted = True
        self._raise_exit_goal(leg, account, order)
        self._emit(
            leg,
            "note",
            f"{self._who(account)}: the engine already had {order.kind} order {order.intent_id} for "
            f"{plural(quantity, leg.unit)}, sent before the leg handler stopped; it counts as that, not as the "
            f"{plural(asked, leg.unit)} asked for now.",
        )
        return True

    @staticmethod
    def _taken_out(leg: Leg, account: LegAccount) -> None:
        if leg.state not in OPEN_STATES or account.closed_out or not account.taken_over:
            return
        if account.entered == 0 or any(not o.final for o in account.entries()):
            return
        if account.pending_exit >= account.held:
            account.closed_out = True

    def _order_changed(
        self,
        leg: Leg,
        account: LegAccount,
        order: LegOrder,
        entered_before: int,
        exited_before: int,
        phase_before: str,
        final_before: bool,
    ) -> None:
        who = self._who(account)
        notes: list[str] = []
        kind = "fill"
        exit_leg: str | None = None
        short = order.final and order.filled < order.lots
        stopped_now = False
        if order.kind == STOP:
            kind, stopped_now = self._stop_changed(leg, account, order, exited_before, notes)
        elif order.kind == "entry":
            absorbed = self._settle_cut(account, order) if order.final and order.cut else None
            if account.entered > entered_before:
                notes.append(
                    f"{who}: entry filled {account.entered} of {plural(account.lots, leg.unit)}"
                    f" at an average of {money(account.entry_avg)}"
                )
                if (
                    self._by_fill(leg)
                    and leg.state in OPEN_STATES
                    and not account.closed_out
                    and not account.levels
                ):
                    built = self._account_levels(leg, account)
                    if built:
                        notes.append(built)
            if short:
                if order.cancel == "timeout":
                    notes.append(
                        f"{who}: the LIMIT entry was cancelled after its timeout with "
                        f"{plural(order.filled, leg.unit)} filled"
                    )
                    if account.entered == 0:
                        account.error = "The LIMIT entry wasn't filled before its timeout."
                elif order.cancel == "market":
                    notes.append(self._entry_at_market(leg, account, order))
                elif order.cancel == "cut" and order.status == "REJECTED":
                    kind = "account"
                    exit_leg = self._order_failed(leg, account, order, notes)
                elif order.cancel == "cut":
                    notes.append(self._entry_after_cut(leg, account, order, absorbed or 0))
                elif order.cancel is None:
                    kind = "account"
                    exit_leg = self._order_failed(leg, account, order, notes)
                elif order.cancel == "dropped":
                    notes.append(f"{who}: the scheduled entry was dropped ({self._unsent(order)})")
                elif order.cancel == "kill":
                    notes.append(f"{who}: the entry was cancelled: the account was stopped")
                elif order.cancel == "hedge":
                    kind = "account"
                    notes.append(f"{who}: the entry held for the hedge was dropped: its hedge wasn't filled")
        else:
            if account.exited > exited_before:
                notes.append(
                    f"{who}: exit filled {plural(account.exit_fills, leg.unit)} at an average of {money(account.exit_avg)}"
                )
            if short:
                if order.status == "REJECTED" and self._halted(account.account_id) is not None:
                    kind = "account"
                    self._order_failed(leg, account, order, notes)
                elif order.cancel == "timeout":
                    notes.append(f"{who}: the LIMIT exit timed out; sending the rest at MARKET")
                elif order.cancel == "unfilled":
                    account.exit_failed = True
                    account.error = (
                        f"The LIMIT exit wasn't filled in time and was cancelled with "
                        f"{plural(order.filled, leg.unit)} filled."
                    )
                    notes.append(f"{who}: {account.error[0].lower()}{account.error[1:-1]}; someone must act")
                    kind = "account"
                elif order.cancel is None:
                    kind = "account"
                    self._order_failed(leg, account, order, notes)
                elif order.cancel == "dropped":
                    notes.append(f"{who}: the scheduled exit was dropped ({self._unsent(order)})")
        if exit_leg is not None:
            self._alert(
                leg,
                "error",
                "exit_leg",
                f"{leg.strategy_name or 'Strategy'}: {leg.label} exited after an entry failed",
                f"{exit_leg} The leg was exited in every account so the accounts stay in step.",
                account.account_id,
            )
            self._exit(
                leg,
                reason="rejected",
                remark=exit_leg,
                lead="; ".join([*notes, "no retries are left, so the leg is exited in every account"]),
            )
            return
        if account.exited > exited_before:
            self._overfilled(leg, account, notes)
        sent = self._reconcile(leg, account)
        if sent:
            notes.append(f"{who}: sent an exit for {plural(sent, leg.unit)} still held")
        elif order.kind == STOP and order.final and self._stop_cancelling(account):
            notes.append(f"{who}: the exit goes out once the stop order's cancel is final")
        failed = self._check_entry_failure(leg)
        if failed:
            kind = "failed"
            notes.append("No account got an entry fill, so the leg is closed")
        elif leg.final and not final_before:
            kind = "closed"
            notes.append(self._closed_text(leg))
        elif leg.phase == "open" and phase_before == "entering":
            kind = "entry"
            notes.append("Entry complete")
        notes.extend(self._sync_stops(leg, [account]))
        attention = self._check_attention(leg)
        if attention:
            kind = "attention"
        if notes:
            self._emit(leg, kind, "; ".join(notes) + ".")
        elif kind == "fill" and not order.final:
            leg.quiet_note = (order.intent_id, self.clock() + PENDING_NOTE_MS)
        else:
            self._emit(leg, kind, f"{who}: order {order.intent_id} is {order.status.lower()}.")
        if order.kind == STOP and leg.state == DONE:
            self._reindex(leg)
        taken_out = account.closed_out and account.taken_over and account.held == 0 and not account.busy
        if stopped_now or (leg.state in OPEN_STATES and (taken_out or any(a.level_out for a in leg.accounts))):
            self._no_accounts_left(leg, account)

    def _unsent(self, order: LegOrder) -> str:
        reason = (order.reason or "").removeprefix("Not sent: ").rstrip(".")
        return reason or "not sent"

    def _order_failed(self, leg: Leg, account: LegAccount, order: LegOrder, notes: list[str]) -> str | None:
        who = self._who(account)
        entry = order.kind == "entry"
        status = order.status.lower()
        reason = order.reason or f"The {order.kind} order was {status}."
        style = self._style(leg, order.kind, account)
        policy = style["cancelled" if order.status == "CANCELLED" else "rejected"]
        used = account.entry_tries if entry else account.exit_tries
        late = self._learned_late(order)
        allowed = (leg.state in OPEN_STATES and not account.closed_out) if entry else True
        lots = 0
        once = not entry and self._halted(account.account_id) is not None
        restarted = (order.error or {}).get("kind") == ENGINE_RESTARTED
        if used < policy["retries"] and allowed and not once and not restarted and not (entry and late):
            lots = self._entry_missing(leg, account) if entry else self._exit_missing(leg, account)
        if lots > 0:
            used += 1
            if entry:
                account.entry_tries = used
                leg.counters["e"] += 1
                n = leg.counters["e"]
            else:
                account.exit_tries = used
                leg.counters["x"] += 1
                n = leg.counters["x"]
            market = policy["as"] == "market"
            after_ms = int(policy["after"] * 1000)
            price = self.last(leg.instrument)
            self._send(
                leg,
                account,
                order.kind,
                lots,
                n,
                price,
                delay_ms=after_ms,
                attempt=order.attempt + 1,
                market=market,
            )
            how = "at MARKET" if market else "with the same settings"
            notes.append(
                f"{who}: {order.kind} {status}: {reason.rstrip('.')}; retry {used} of {policy['retries']} "
                f"for {plural(lots, leg.unit)} {how} in {seconds(after_ms)}"
            )
            return None
        account.error = reason
        detail = f"{who}: {order.kind} {status}: {account.error}"
        if once:
            detail += " (not sent again: a stopped account's exits are sent only once)"
        elif policy["retries"] and used >= policy["retries"]:
            detail += f" (no retries left after {used} {'retry' if used == 1 else 'retries'})"
        elif policy["retries"] and restarted:
            detail += " (not retried: the engine restarted while sending it; check the broker, then retry by hand)"
        elif policy["retries"] and entry and late:
            detail += " (not retried: the leg handler learned of it too late)"
        if not entry:
            account.exit_failed = True
            notes.append(detail)
            if once:
                self._limit_exit_failed(leg, account, order)
            return None
        notes.append(detail)
        if policy["then"] == "exit_leg" and leg.state in OPEN_STATES:
            return f"{who}'s entry was {status}: {reason.rstrip('.')}."
        if policy["then"] in ACCOUNT_STOPS:
            squareoff = policy["then"] == "squareoff_account"
            notes.append(
                f"{who} takes no new entries from this strategy"
                + (", and its open legs in it are squared off" if squareoff else "")
            )
            self.account_stops.append(
                (
                    leg.strategy_id,
                    account.account_id,
                    squareoff,
                    f"{who}'s entry in {leg.label} was {status}: {reason.rstrip('.')}.",
                    order.intent_id,
                )
            )
        return None

    def _learned_late(self, order: LegOrder) -> bool:
        if order.stale:
            return True
        updated = ms_of(order.updated_at)
        return updated is not None and self.clock() - updated > STALE_MS

    def _overfilled(self, leg: Leg, account: LegAccount, notes: list[str]) -> None:
        who = self._who(account)
        if account.exit_fills > account.entered:
            self._alert(
                leg,
                "critical",
                f"overfill:{account.account_id}",
                f"{leg.strategy_name or 'Strategy'}: {leg.label} exited more than it held in {who}",
                f"{who}: exit orders filled {plural(account.exit_fills, leg.unit)} against "
                f"{plural(account.entered, leg.unit)} entered. Check the position at the broker.",
                account.account_id,
            )
        live = [o for o in account.orders if o.kind in EXIT_SIDE and not o.final and not o.scheduled]
        if sum(o.pending for o in live) <= account.held:
            return
        cancelled = 0
        for order in live:
            if order.cancel:
                continue
            self._cancel(leg, account, order, "excess")
            cancelled += 1
        if cancelled:
            notes.append(
                f"{who}: a late fill left more exit orders open than the account holds; cancelling them, and "
                f"what is still held goes out once the cancels are final"
            )
