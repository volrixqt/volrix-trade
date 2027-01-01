from __future__ import annotations

from typing import Any

from ..config.manager import DEFAULT_EXIT_REMARK, DIRECT_PREFIX, WAIT_CANCELLED
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import CALLER_REASONS, DONE, OPEN_STATES, SAFETY_REASONS, WT
from ..models.values import iso_ms, money, plural, seconds, whole


class ExitMixin:
    def _freeze_strategy(
        self,
        strategy_id: str,
        skip: Leg | None,
        reason: str,
        remark: str,
        lead: str,
        managed_only: bool = False,
    ) -> list[Leg]:
        exited = []
        for other in self._strategy_legs(strategy_id):
            if other is skip or other.archived:
                continue
            if managed_only and other.leg_id.startswith(DIRECT_PREFIX):
                continue
            frozen_now = not other.reentry_frozen
            other.reentry_frozen = True
            other.ended = True
            if other.state != DONE:
                self._exit(other, reason=reason, remark=remark, kind="exit", lead=lead)
                exited.append(other)
            elif frozen_now and self._latest(other.strategy_id, other.leg_id) is other:
                self._emit(other, "modified", f"Re-entry stopped: {lead}.")
        return exited

    def _squareoff_others(self, leg: Leg, why: str) -> None:
        leg.ended = True
        self._freeze_strategy(
            leg.strategy_id,
            leg,
            "squareoff",
            f"Square off: {why}",
            f"squared off because {why}",
            managed_only=True,
        )

    def _exit_missing(self, leg: Leg, account: LegAccount, exclude: LegOrder | None = None) -> int:
        held = account.held
        if leg.state == DONE or account.closed_out:
            remaining = held
        else:
            goal = account.exit_goal - sum(min(o.cut, o.pending) for o in account.entries())
            remaining = min(max(goal - account.exited, 0), held)
        return (
            remaining
            - sum(o.pending for o in account.exits() if o is not exclude)
            - sum(o.pending for o in account.stops())
        )

    def _closed_text(self, leg: Leg) -> str:
        pnls = [a.pnl(leg.sign, leg.lot_size, leg.digits) for a in leg.accounts if a.entered]
        known = [p for p in pnls if p is not None]
        if known and len(known) == len(pnls):
            return f"Closed in every account; realised P&L {leg.amount(sum(known))}"
        return "Closed in every account"

    def _reconcile(
        self, leg: Leg, account: LegAccount, shared: list[int] | None = None, delay_ms: int | None = None
    ) -> int:
        if account.exit_failed:
            return 0
        now = self.clock()
        missing = self._exit_missing(leg, account)
        live = account.live_stops()
        if missing + sum(o.pending for o in live) > 0 and self._limit_holds(leg, account, now):
            return 0
        if live:
            need = missing + sum(o.pending for o in live)
            if need > 0:
                for stop in live:
                    if stop.cancel or (stop.chase_at_ms is not None and stop.pending >= need):
                        continue
                    self._cancel(leg, account, stop, "chase" if stop.chase_at_ms is not None else "exit")
                if delay_ms is not None and not any(
                    o.cancel == "chase" or o.chase_at_ms is not None for o in live
                ):
                    due = now + delay_ms
                    account.exit_due_ms = (
                        due if account.exit_due_ms is None else min(account.exit_due_ms, due)
                    )
            return 0
        if delay_ms is None:
            delay_ms = 0 if account.exit_due_ms is None else max(account.exit_due_ms - now, 0)
        account.exit_due_ms = None
        if missing <= 0:
            return 0
        price = self.last(leg.instrument)
        price = price if price is not None else leg.exit_price
        waiting = next((o for o in account.exits() if o.scheduled), None)
        if waiting is not None:
            waiting.lots += missing
            waiting.send_at_ms = min(waiting.send_at_ms or now, now + delay_ms)
            if waiting.send_at_ms <= now:
                self._place(leg, account, waiting, price)
            return missing
        if shared:
            n = shared[0]
        else:
            leg.counters["x"] += 1
            n = leg.counters["x"]
            if shared is not None:
                shared.append(n)
        self._send(leg, account, "exit", missing, n, price, delay_ms=delay_ms)
        return missing

    def _check_attention(self, leg: Leg) -> bool:
        needing = leg.needing()
        raised = bool(needing) and not leg.attention_flag
        leg.attention_flag = bool(needing)
        before = {key for key in leg.alerts if key.startswith("attn:")}
        now = {leg.told(a) for a in needing}
        leg.alerts.difference_update(before - now)
        leg.alerts.update(now)
        # A stopped account's failed exit has its own alert (see _limit_exit_failed).
        accounts = [
            a
            for a in needing
            if (raised or leg.told(a) not in before) and not (self._limit_tried(a) and not a.stuck_cancels())
        ]
        if accounts:
            exits = [a for a in accounts if not a.stuck_cancels()]
            parts = []
            if exits:
                detail = "; ".join(
                    f"{self._who(a)} holds {plural(a.held, leg.unit)} ({a.error or 'no order pending'})"
                    for a in exits
                )
                parts.append(f"An exit didn't complete. {detail}.")
            for account in accounts:
                for order in account.stuck_cancels():
                    parts.append(
                        f"{self._who(account)}: order {order.intent_id} still isn't cancelled or filled after "
                        f"{order.cancel_count} cancel requests, so Volrix doesn't know whether it filled. "
                        "Check it at the broker, then cancel it from Orders, or exit or mark the account flat "
                        "from Positions."
                    )
            if exits:
                parts.append("Exit or mark the account flat from Positions.")
            key = f"attention:{'.'.join(sorted(leg.told(a) for a in accounts))}"
            leg.alerts.discard(key)
            self._alert(
                leg,
                "critical",
                key,
                f"{leg.strategy_name or 'Strategy'}: {leg.label} needs attention",
                " ".join(parts),
                accounts[0].account_id if len(accounts) == 1 else None,
            )
        return raised or bool(accounts)

    def _exit(
        self,
        leg: Leg,
        *,
        reason: str,
        remark: str,
        price: float | None = None,
        kind: str = "exit",
        lead: str | None = None,
        by_hand: bool = False,
    ) -> bool:
        if leg.state == DONE:
            return False
        now = self.clock()
        if leg.state == WT or not leg.position:
            leg.state = DONE
            leg.position = False
            leg.wait_trigger = None
            leg.exit_reason = "cancelled"
            leg.exit_remark = remark
            leg.exit_at = iso_ms(now)
            self._reindex(leg)
            self._emit(leg, "exit", f"{lead or remark}. The waiting leg was cancelled before it entered.")
            return True
        price = price if price is not None else self.last(leg.instrument)
        leg.state = DONE
        leg.position = False
        leg.exit_price = price
        if leg.underlying:
            spot = self.last(leg.underlying)
            leg.exit_spot = spot if spot is not None else self.closed(leg.underlying)
        leg.exit_at = iso_ms(now)
        leg.exit_reason = reason
        leg.exit_remark = remark
        if price is not None and leg.entry_price is not None:
            leg.booked_pnl += (price - leg.entry_price) * leg.open_lots * leg.lot_size * leg.sign
        leg.open_lots = 0
        self._reindex(leg)
        cancelling = 0
        dropping = 0
        for account in leg.accounts:
            for order in account.entries():
                if not order.final and not order.cancel:
                    if order.scheduled:
                        dropping += 1
                    else:
                        cancelling += 1
                    self._cancel(leg, account, order, "exit")
        delay_ms = 0 if reason in SAFETY_REASONS else self._delay_ms(leg, "exit")
        working, chased, stopping = self._stops_at_exit(leg, reason, now)
        shared: list[int] = []
        sent_lots = 0
        sent_accounts = 0
        for account in leg.accounts:
            if account.exit_failed and not by_hand and self._limit_tried(account):
                continue
            if by_hand:
                self._by_hand(account)
            account.exit_failed = False
            account.exit_tries = 0
            wait_ms = 0 if by_hand and self._halted(account.account_id) is not None else delay_ms
            sent = self._reconcile(leg, account, shared, wait_ms)
            if sent:
                sent_lots += sent
                sent_accounts += 1
        self._reindex(leg)
        parts = [lead or remark]
        if price is not None:
            parts.append(f"exit reference {money(price)}")
        waiting = 0
        if not (chased or stopping):
            waiting = sum(1 for a in leg.accounts if a.held > 0 and self._stop_cancelling(a))
        held = sum(1 for a in leg.accounts if a.held > 0 and a.limit_wait)
        if sent_lots:
            when = f" in {seconds(delay_ms)}" if delay_ms else ""
            parts.append(
                f"exiting {plural(sent_lots, leg.unit)} in {plural(sent_accounts, 'accounts')}{when}"
            )
        elif not (cancelling or working or chased or stopping or waiting or held) and not any(
            a.pending_exit for a in leg.accounts
        ):
            parts.append("nothing was held to exit")
        if held:
            parts.append(f"the exit in {plural(held, 'accounts')} stopped by a limit goes out once it is safe to send")
        if working:
            parts.append(
                f"the stop order is the exit in {plural(working, 'accounts')} and is chased if it isn't "
                f"filled in {self._chase_after(leg):g} s"
            )
        if chased:
            parts.append(
                f"cancelling the stop order in {plural(chased, 'accounts')} because it can't fill at its limit "
                f"or wasn't triggered; what is left goes out as an exit once the cancel is final"
            )
        if stopping:
            parts.append(
                f"cancelling the stop order in {plural(stopping, 'accounts')} first; the exit goes out once "
                f"the cancel is final"
            )
        if waiting:
            parts.append(
                f"the exit in {plural(waiting, 'accounts')} goes out once its stop order's cancel is final"
            )
        if cancelling:
            parts.append(f"cancelling the pending entry in {plural(cancelling, 'accounts')}")
        if dropping:
            parts.append(f"the entry not yet sent in {plural(dropping, 'accounts')} is dropped")
        self._emit(leg, kind, "; ".join(parts) + ".")
        self._check_attention(leg)
        return True

    def _reason(self, request: dict[str, Any], default: str) -> str:
        reason = str(request.get("reason") or default)
        return reason if reason in CALLER_REASONS else default

    def _op_exit(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        reason = self._reason(request, "strategy")
        if leg.state == DONE:
            if reason != "manual" and not leg.ended:
                leg.ended = True
                self._emit(
                    leg,
                    "modified",
                    f"The strategy asked to exit {leg.label} after it had already closed "
                    f"({leg.exit_reason}); it can't be re-entered.",
                )
            raise LegError(f"{leg.label} is already done.")
        remark = str(request.get("remark") or DEFAULT_EXIT_REMARK)
        if leg.state == WT and remark == DEFAULT_EXIT_REMARK:
            remark = WAIT_CANCELLED
        lead = "Manual exit" if reason == "manual" else f"Exit requested ({remark})"
        if reason != "manual":
            leg.ended = True
        self._exit(leg, reason=reason, remark=remark, lead=lead, by_hand=reason == "manual")
        return {"ok": True, "leg": leg}

    def _op_partial_exit(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        lots = whole(request.get("lots"), "lots")
        if leg.state not in OPEN_STATES or not leg.position:
            raise LegError(f"{leg.label} isn't open.")
        remark = str(request.get("remark") or "Partial exit")
        if lots >= leg.open_lots:
            reason = self._reason(request, "strategy")
            self._exit(
                leg,
                reason=reason,
                remark=remark,
                lead=f"{remark}: all {plural(leg.open_lots, leg.unit)}",
                by_hand=reason == "manual",
            )
            return {"ok": True, "leg": leg}
        price = self.last(leg.instrument)
        reference = price if price is not None else leg.entry_price
        if reference is not None and leg.entry_price is not None:
            leg.booked_pnl += (reference - leg.entry_price) * lots * leg.lot_size * leg.sign
        leg.open_lots -= lots
        delay_ms = self._delay_ms(leg, "exit")
        shared: list[int] = []
        sent_lots = 0
        sent_accounts = 0
        stopping = 0
        reduced = cut = 0
        for account in leg.accounts:
            if account.closed_out:
                continue
            account.exit_goal += lots * account.multiplier
            fewer, cancelled = self._cut_entries(leg, account, lots * account.multiplier)
            reduced += 1 if fewer else 0
            cut += 1 if cancelled else 0
            account.exit_tries = 0
            account.stop_retry_at_ms = None
            cancelling = self._stop_cancelling(account)
            sent = self._reconcile(leg, account, shared, delay_ms)
            if sent:
                sent_lots += sent
                sent_accounts += 1
            if not cancelling and self._stop_cancelling(account):
                stopping += 1
        when = f" in {seconds(delay_ms)}" if delay_ms and sent_lots else ""
        first = (
            f"; cancelling the stop order in {plural(stopping, 'accounts')} first, then exiting there and "
            f"placing the stop again for what is left"
            if stopping
            else ""
        )
        entries = ""
        if reduced:
            entries += f"; the entry not yet sent is made smaller in {plural(reduced, 'accounts')}"
        if cut:
            entries += (
                f"; cancelling the unfilled LIMIT entry in {plural(cut, 'accounts')} to send it again for "
                f"less, instead of entering and exiting"
            )
        self._emit(
            leg,
            "partial_exit",
            f"{remark}: closing {plural(lots, leg.unit)} at {money(reference)} (reference), "
            f"{plural(sent_lots, leg.unit)} in {plural(sent_accounts, 'accounts')}{when}{first}{entries}; "
            f"{plural(leg.open_lots, leg.unit)} stay open.",
        )
        self._check_attention(leg)
        return {"ok": True, "leg": leg}

    def _op_squareoff(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        if not strategy_id:
            raise LegError("Give the strategy_id to square off.")
        reason = self._reason(request, "squareoff")
        remark = str(request.get("remark") or "Square off")
        touched = self._freeze_strategy(strategy_id, None, reason, remark, f"strategy square off ({remark})")
        return {"ok": True, "legs": touched}
