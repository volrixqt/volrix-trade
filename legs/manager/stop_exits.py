from __future__ import annotations

from core.trading.orders import ENGINE_RESTARTED

from ..config.manager import STOP_CANCEL_STUCK_MS, STOP_CANCEL_WARN_MS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import DONE, OPEN_STATES
from ..models.values import money, ms_of, plural, seconds
from . import risk


class StopExitsMixin:
    def _awaiting_stop(self, leg: Leg) -> bool:
        return any(o.chase_at_ms is not None and not o.cancel for a in leg.accounts for o in a.live_stops())

    def _stop_cancelling(self, account: LegAccount) -> bool:
        return any(o.cancel for o in account.live_stops())

    def _chase_jumped(self, leg: Leg, price: float) -> None:
        notes = []
        for account in leg.accounts:
            for order in account.live_stops():
                if order.cancel or order.chase_at_ms is None or order.price is None:
                    continue
                if risk.stop_jumped(order.side, price, order.price):
                    self._cancel(leg, account, order, "chase")
                    notes.append(
                        f"{self._who(account)}: the price {money(price)} is past the stop order's limit "
                        f"{money(order.price)}, so it can't fill there; cancelling it, and what is left goes "
                        f"out as an exit once the cancel is final"
                    )
        if notes:
            self._reindex(leg)
            self._emit(leg, "note", "; ".join(notes) + ".")

    def _stops_at_exit(self, leg: Leg, reason: str, now: int) -> tuple[int, int, int]:
        counts = {"working": 0, "chased": 0, "stopping": 0}
        for account in leg.accounts:
            for outcome in self._account_stops_at_exit(leg, account, reason, now):
                counts[outcome] += 1
        return counts["working"], counts["chased"], counts["stopping"]

    def _account_stops_at_exit(self, leg: Leg, account: LegAccount, reason: str, now: int) -> list[str]:
        outcomes = []
        price = self.last(leg.instrument)
        chase_after = self._chase_after(leg)
        account.stop_retry_at_ms = None
        for order in account.live_stops():
            if order.cancel:
                if reason == "sl" and order.cancel in ("replace", "removed"):
                    order.cancel = "chase"
                continue
            if order.chase_at_ms is not None:
                continue
            if reason != "sl":
                self._cancel(leg, account, order, "exit")
                outcomes.append("stopping")
                continue
            triggered = (
                price is not None
                and order.trigger_price is not None
                and risk.stop_crossed(order.side, price, order.trigger_price)
            )
            jumped = (
                price is not None
                and order.price is not None
                and risk.stop_jumped(order.side, price, order.price)
            )
            if triggered and not jumped and order.pending >= account.held and chase_after > 0:
                order.chase_at_ms = now + int(chase_after * 1000)
                outcomes.append("working")
            else:
                self._cancel(leg, account, order, "chase")
                outcomes.append("chased")
        return outcomes

    def _stop_changed(
        self, leg: Leg, account: LegAccount, order: LegOrder, exited_before: int, notes: list[str]
    ) -> tuple[str, bool]:
        who = self._who(account)
        kind = "fill"
        stopped_now = False
        chase_after = self._chase_after(leg)
        if account.exited > exited_before:
            notes.append(
                f"{who}: stop order filled {order.filled} of {plural(order.lots, leg.unit)} at an average of "
                f"{money(order.average_price)}"
            )
            if leg.state in OPEN_STATES and not account.closed_out:
                account.stopped = True
                account.closed_out = True
                account.stop_retry_at_ms = None
                stopped_now = True
                kind = "account"
                if account.levels is not None and self._by_fill(leg):
                    index, rules = self._primary(leg, account)
                    valid = index is not None and 0 <= index < len(rules)
                    account.levels.update(
                        exit_reason="sl",
                        hit_sl=index if valid else None,
                        exit_price=rules[index]["value"] if valid else order.trigger_price,
                        exit_at_ms=self.clock(),
                    )
                for entry in account.entries():
                    self._cancel(leg, account, entry, "exit")
                text = (
                    f"{who} was closed by its stop order at the broker and won't be entered again by this leg"
                )
                if any(a is not account and not a.closed_out and (a.held or a.busy) for a in leg.accounts):
                    text += "; the leg stays open in the other accounts"
                notes.append(text)
            if account.stopped and not order.final and not order.cancel and order.chase_at_ms is None:
                order.chase_at_ms = self.clock() + int(chase_after * 1000)
                notes.append(
                    f"{who}: the rest of the stop order is chased if it isn't filled in {chase_after:g} s"
                )
        if order.final and order.filled < order.lots:
            filled = plural(order.filled, leg.unit)
            if order.cancel is None:
                kind = "account"
                self._stop_failed(leg, account, order, notes)
            elif order.cancel == "replace":
                notes.append(f"{who}: stop order {order.intent_id} was cancelled to be placed again")
            elif order.cancel == "removed":
                notes.append(f"{who}: stop order {order.intent_id} was cancelled; the stop is watched here")
            elif order.cancel == "flat":
                notes.append(f"{who}: stop order {order.intent_id} was cancelled")
            else:
                notes.append(f"{who}: stop order {order.intent_id} was cancelled with {filled} filled")
        elif not order.final and not notes:
            kind = "note"
            notes.append(
                f"{who}: stop order {order.intent_id} is {order.status.lower()} at the broker: trigger "
                f"{money(order.trigger_price)}"
                + (
                    f", limit {money(order.price)}"
                    if order.price is not None
                    else ", at market once triggered"
                )
            )
        return kind, stopped_now

    def _stop_failed(self, leg: Leg, account: LegAccount, order: LegOrder, notes: list[str]) -> None:
        who = self._who(account)
        status = order.status.lower()
        reason = (order.reason or f"The stop order was {status}.").rstrip(".")
        at = ms_of(order.updated_at) or self.clock()
        until = min((t for t in (order.until_ms, leg.stop_until_ms) if t is not None), default=None)
        if until is not None and at >= until:
            notes.append(
                f"{who}: stop order {order.intent_id} ended with the session ({status}); the stop is watched "
                f"here until the next session's stop orders are placed"
            )
            return
        if leg.state not in OPEN_STATES or account.closed_out:
            notes.append(f"{who}: stop order {order.intent_id} {status}: {reason}")
            return
        cancelled = order.status == "CANCELLED"
        policy = self._stop_retry_policy(leg, cancelled)
        used = account.stop_cancels if cancelled else account.stop_rejects
        restarted = (order.error or {}).get("kind") == ENGINE_RESTARTED
        if used < policy["retries"] and not restarted:
            used += 1
            if cancelled:
                account.stop_cancels = used
            else:
                account.stop_rejects = used
            after_ms = int(policy["after"] * 1000)
            account.stop_retry_at_ms = self.clock() + after_ms
            text = (
                f"{who}: stop order {order.intent_id} {status}: {reason}; placing it again in "
                f"{seconds(after_ms)} (retry {used} of {policy['retries']}); the stop is watched here meanwhile"
            )
        else:
            account.stop_watching = True
            account.stop_retry_at_ms = None
            left = "no retries are left, so " if policy["retries"] and not restarted else ""
            text = (
                f"{who}: stop order {order.intent_id} {status}: {reason}; {left}this account's stop is watched "
                f"here only for the rest of the leg"
            )
        notes.append(text)
        self._alert(
            leg,
            "warning",
            f"stop:{order.intent_id}",
            f"{leg.strategy_name or 'Strategy'}: {leg.label} stop order {status} in {who}",
            text + ".",
            account.account_id,
        )

    def _stop_timers(self, leg: Leg, now: int) -> None:
        notes = []
        chase_after = None
        for account in leg.accounts:
            who = self._who(account)
            for order in account.live_stops():
                if order.cancel:
                    key = f"stopcancel:{order.intent_id}"
                    if (
                        order.cancel_at_ms is not None
                        and now - order.cancel_at_ms >= STOP_CANCEL_WARN_MS
                        and key not in leg.alerts
                    ):
                        text = (
                            f"{who}: the cancel of stop order {order.intent_id} isn't final after "
                            f"{seconds(now - order.cancel_at_ms)}; the engine keeps trying, and the exit waits "
                            f"for it"
                        )
                        notes.append(text)
                        self._alert(
                            leg,
                            "warning",
                            key,
                            f"{leg.strategy_name or 'Strategy'}: {leg.label} stop order cancel is slow in {who}",
                            text + ".",
                            account.account_id,
                        )
                    stuck = f"stopstuck:{order.intent_id}"
                    if (
                        (leg.state == DONE or account.closed_out)
                        and order.cancel_at_ms is not None
                        and now - order.cancel_at_ms >= STOP_CANCEL_STUCK_MS
                        and stuck not in leg.alerts
                    ):
                        text = (
                            f"{who}: {leg.label} has to exit, but the cancel of its stop order {order.intent_id} "
                            f"still isn't final after {seconds(now - order.cancel_at_ms)}, so no exit order has "
                            f"gone out and the position is still open. Check the order at the broker; exit or "
                            f"mark the account flat from Positions"
                        )
                        notes.append(text)
                        self._alert(
                            leg,
                            "critical",
                            stuck,
                            f"{leg.strategy_name or 'Strategy'}: {leg.label} can't exit in {who}",
                            text + ".",
                            account.account_id,
                        )
                    continue
                if order.chase_at_ms is not None and now >= order.chase_at_ms:
                    chase_after = self._chase_after(leg) if chase_after is None else chase_after
                    self._cancel(leg, account, order, "chase")
                    notes.append(
                        f"{who}: stop order {order.intent_id} isn't filled {chase_after:g} s after the stop "
                        f"was hit; cancelling it, and what is left goes out as an exit once the cancel is final"
                    )
        if leg.state == DONE and notes:
            self._reindex(leg)
        notes.extend(self._sync_stops(leg, now=now))
        if notes and leg.trail_due:
            self._emit_trail(leg, now, notes)
        elif notes:
            self._emit(leg, "note", "; ".join(notes) + ".")

    def _stop_close(self, leg: Leg) -> None:
        lead = "every account that entered was closed by its stop order at the broker"
        index = leg.primary_sl
        if index is not None and 0 <= index < len(leg.sl_levels):
            level = leg.sl_levels[index]
            remark = risk.exit_remark("SL Hit", level)
            self._hit(
                leg, "sl", index, level["value"], lead=f"{remark}: {lead} (level {money(level['value'])})"
            )
            return
        self._exit(leg, reason="sl", remark="SL Hit", kind="sl", lead=f"SL Hit: {lead}")
