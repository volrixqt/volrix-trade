from __future__ import annotations

import logging
from typing import Any

from core.trading import protection

from ..config.manager import (
    CANCEL_RETRY_MS,
    CANCEL_SENDS,
    CHASE_EVERY_MS,
    CHASE_GAP_MS,
    ENGINE_SILENT_MS,
    FORGET_EVERY_MS,
    NO_PRICE_CHECK_MS,
    REPLY_TTL_MS,
    STALE_MS,
    TRAIL_EVENT_MS,
)
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import DONE, OPEN_STATES, STOP
from ..models.values import iso_ms, money, ms_of, plural, seconds
from . import risk

log = logging.getLogger("volrix.legs")


class TimersMixin:
    def tick_clock(self, now: int | None = None) -> None:
        now = self.clock() if now is None else now
        self._roll_closes(now)
        self._note_marks(now)
        if self.limits:
            self._check_limits(now)
        for leg in list(self.legs.values()):
            if leg.state == DONE and leg.final and not leg.trail_due:
                continue
            try:
                self._timers(leg, now)
                self._engine_silent(leg, now)
            except Exception:
                log.exception("Leg %s %s timers failed", leg.uid, leg.label)
        if now - self.price_checked_ms >= NO_PRICE_CHECK_MS:
            self.price_checked_ms = now
            self._check_prices(now)
        self._after()
        if self.replies:
            for cmd_id, (at, _) in list(self.replies.items()):
                if now - at > REPLY_TTL_MS:
                    del self.replies[cmd_id]
        if now - self.forgot_at >= FORGET_EVERY_MS:
            self.forgot_at = now
            self.forget(now)

    def next_due(self, now: int, horizon: int) -> int:
        due = now + horizon
        for leg in self.legs.values():
            if leg.final:
                continue
            if leg.state != DONE:
                for at in (leg.expiry_exit_at_ms, leg.session_exit_at_ms):
                    if at and now < at < due:
                        due = at
            for account in leg.accounts:
                at = account.stop_retry_at_ms
                if at and now < at < due:
                    due = at
                for order in account.orders:
                    if order.final or order.cancel:
                        continue
                    at = order.send_at_ms if order.scheduled else order.timeout_at_ms
                    if at and now < at < due:
                        due = at
                    at = order.chase_at_ms
                    if at and now < at < due:
                        due = at
        return due

    def _engine_silent(self, leg: Leg, now: int) -> None:
        for account in leg.accounts:
            for order in account.orders:
                if order.final or order.version or order.scheduled or order.resend or order.kind == STOP:
                    continue
                sent = ms_of(order.sent_at)
                if sent is None or now - sent < ENGINE_SILENT_MS:
                    continue
                who = self._who(account)
                self._alert(
                    leg,
                    "critical",
                    f"silent:{order.intent_id}",
                    f"{leg.strategy_name or 'Strategy'}: the order engine isn't answering for {who}",
                    f"{who}: {order.kind} order {order.intent_id} for {leg.label} got no answer from the order "
                    f"engine in {seconds(now - sent)}. Check that the engine is running (Settings → Services); "
                    f"until it answers nothing reaches the broker.",
                    account.account_id,
                )

    def _timers(self, leg: Leg, now: int) -> None:
        if leg.state != DONE:
            if leg.expiry_exit_at_ms and now >= leg.expiry_exit_at_ms:
                self._exit(
                    leg, reason="expiry", remark="Exiting option on expiry.", lead="Expiry cutoff reached"
                )
            elif leg.session_exit_at_ms and now >= leg.session_exit_at_ms:
                self._exit(
                    leg, reason="session", remark="Intraday session end.", lead="Session cutoff reached"
                )
        for account in list(leg.accounts):
            for order in list(account.orders):
                if order.final:
                    continue
                if order.resend:
                    if not order.version:
                        if not order.cancel and self._limit_holds(leg, account, now):
                            continue
                        self._dispatch(leg, account, order, None, iso_ms(now))
                    order.resend = False
                if order.scheduled:
                    if order.send_at_ms is None or now >= order.send_at_ms:
                        self._fire(leg, account, order, now)
                    continue
                if order.cancel:
                    if order.cancel_sent_ms is not None and now - order.cancel_sent_ms >= CANCEL_RETRY_MS:
                        if order.cancel_count < CANCEL_SENDS:
                            self._send_cancel(account, order)
                        elif not order.cancel_stuck:
                            self._cancel_stuck(leg, account, order)
                    continue
                if not order.timeout_at_ms:
                    continue
                if now < order.timeout_at_ms:
                    self._chase_limit(leg, account, order, now)
                    continue
                self._not_filled(leg, account, order, now)
        self._stop_timers(leg, now)
        if leg.trail_due and now - leg.trail_emitted_ms >= TRAIL_EVENT_MS:
            self._emit_trail(leg, now)
        if leg.quiet_note is not None and now >= leg.quiet_note[1]:
            found = leg.order(leg.quiet_note[0])
            leg.quiet_note = None
            if found is not None and not found[1].final:
                account, order = found
                self._emit(
                    leg, "note", f"{self._who(account)}: order {order.intent_id} is {order.status.lower()}."
                )

    def _cancel_stuck(self, leg: Leg, account: LegAccount, order: LegOrder) -> None:
        order.cancel_stuck = True
        self._emit(
            leg,
            "account",
            f"{self._who(account)}: order {order.intent_id} still isn't final after {order.cancel_count} "
            "cancel requests; no more are sent. Check it at the broker.",
        )
        self._check_attention(leg)

    def _fire(self, leg: Leg, account: LegAccount, order: LegOrder, now: int) -> None:
        who = self._who(account)
        entry = order.kind == "entry"
        due = order.send_at_ms if order.send_at_ms is not None else now
        before = (account.entered, account.exited, leg.phase, leg.final)
        if entry and (leg.state not in OPEN_STATES or account.closed_out):
            self._drop(order, "CANCELLED", "Not sent: the leg is no longer open.", "dropped")
            self._order_changed(leg, account, order, *before)
            return
        if entry and self.hedge_waits and self._hedge_blocks(leg, account, order):
            return
        if entry and now - due > STALE_MS:
            order.stale = True
            self._drop(
                order,
                "REJECTED",
                f"Not sent: it was due {(now - due) // 1000} s ago, while the leg handler was down.",
                None,
            )
            self._order_changed(leg, account, order, *before)
            return
        missing = (
            self._entry_missing(leg, account, order) if entry else self._exit_missing(leg, account, order)
        )
        lots = min(order.lots, missing)
        if lots <= 0:
            what = "enter" if entry else "exit"
            self._drop(order, "CANCELLED", f"Not sent: nothing is left to {what}.", "dropped")
            self._order_changed(leg, account, order, *before)
            return
        if not entry and self._limit_holds(leg, account, now):
            return
        order.lots = lots
        price = self.last(leg.instrument)
        if price is None:
            price = leg.entry_price if entry else (leg.exit_price or leg.entry_price)
        self._place(leg, account, order, price)
        how = f"LIMIT at {money(order.price)}" if order.order_type == "LIMIT" else "MARKET"
        what = "retry" if order.attempt > 1 else "delayed order"
        if self.hedge_waits.pop(order.intent_id, None) is not None:
            what = "entry held for the hedge"
        self._emit(
            leg,
            "note",
            f"{who}: sent the {what} to {order.kind} {plural(lots, leg.unit)} at {how} "
            f"({order.intent_id}, attempt {order.attempt}).",
        )

    def _reprice(
        self,
        leg: Leg,
        account: LegAccount,
        order: LegOrder,
        now: int,
        style: dict[str, Any],
        head: str,
        last: float | None,
    ) -> None:
        rule = style["not_filled"]
        order.rounds += 1
        order.timeout_at_ms = now + int(rule["after"] * 1000)
        step = f"re-price {order.rounds} of {rule['reprice']}"
        price, source = self.limit_base(leg.instrument, order.side, style["buffer"], last)
        if price is None:
            self._emit(leg, "note", f"{head}; there is no live price, so it stays ({step}).")
            return
        new = risk.limit_price(order.side, price, style["buffer"], style["buffer_type"], leg.tick_size)
        if order.price is not None and float(new) == order.price:
            self._emit(leg, "note", f"{head}; the new price would be the same, so it stays ({step}).")
            return
        order.modifies += 1
        order.price = float(new)
        self._send_modify(account, order, new)
        self._emit(
            leg,
            "note",
            f"{head}; moving it to {money(order.price)} from {source} {money(price)} ({step}).",
        )

    def _chase_limit(self, leg: Leg, account: LegAccount, order: LegOrder, now: int) -> None:
        if order.kind not in ("entry", "exit") or order.order_type != "LIMIT" or order.price is None:
            return
        style = self._style(leg, order.kind, account)
        rule = style["not_filled"]
        chase = rule.get("chase") or 0
        if style["type"] != "LIMIT" or chase <= 0 or order.rounds >= rule["reprice"]:
            return
        after_ms = int(rule["after"] * 1000)
        if now - (order.timeout_at_ms - after_ms) < CHASE_GAP_MS:
            return
        price, _ = self.limit_base(leg.instrument, order.side, style["buffer"], self.last(leg.instrument))
        if price is None:
            return
        if style["buffer"] < 0:
            price = float(risk.limit_price(order.side, price, style["buffer"], style["buffer_type"], leg.tick_size))
        away = price - order.price if order.side == "BUY" else order.price - price
        gap = order.price * chase / 100 if rule.get("chase_type", "%") == "%" else chase
        if away <= 0 or away < gap:
            return
        size = f"{chase:g} %" if rule.get("chase_type", "%") == "%" else f"{chase:g} pts"
        head = (
            f"{self._who(account)}: the price moved {money(away)} past the LIMIT {order.kind} at "
            f"{money(order.price)}, beyond the {size} chase"
        )
        self._reprice(leg, account, order, now, style, head, self.last(leg.instrument))

    def _chase(self, leg: Leg, account: LegAccount, order: LegOrder, now: int) -> None:
        who = self._who(account)
        percent = order.protection or self._market_protection(leg)
        if order.rounds >= protection.CHASE_ROUNDS:
            order.timeout_at_ms = None
            if order.chase_alerted:
                return
            order.chase_alerted = True
            last = self.last(leg.instrument)
            working = f"LIMIT at {money(order.band)}" if order.band is not None else "at market"
            text = (
                f"{who}: the protected market {order.kind} {order.intent_id} isn't filled after "
                f"{protection.CHASE_ROUNDS} re-prices; it stays working {working} (last price {money(last)}). "
                "Nothing more is done automatically: change or cancel it at the broker, or act from Positions."
            )
            self._emit(leg, "note", text)
            self._alert(
                leg,
                "critical",
                f"chase:{order.intent_id}",
                f"{leg.strategy_name or 'Strategy'}: {leg.label} {order.kind} not filled",
                text,
                account.account_id,
            )
            return
        order.rounds += 1
        order.timeout_at_ms = now + CHASE_EVERY_MS
        quote = self.touch(leg.instrument, order.side)
        base = risk.limit_base(order.side, quote, self.last(leg.instrument))
        if base is None:
            return
        new = risk.limit_price(order.side, base, percent, "%", leg.tick_size)
        if order.band is not None and float(new) == order.band:
            return
        source = (
            "the last price"
            if quote is None or base != quote
            else "the best bid"
            if order.side == "SELL"
            else "the best ask"
        )
        order.modifies += 1
        order.order_type = "LIMIT"
        order.band = order.price = float(new)
        self._send_modify(account, order, new, prefix="c", order_type="LIMIT")
        self._emit(
            leg,
            "note",
            f"{who}: the protected market {order.kind} isn't filled yet; moving it to LIMIT {money(order.price)}, "
            f"{percent:g}% past {source} {money(base)} (chase {order.rounds} of {protection.CHASE_ROUNDS}).",
        )

    def _not_filled(self, leg: Leg, account: LegAccount, order: LegOrder, now: int) -> None:
        if order.protection is not None and order.kind != STOP:
            self._chase(leg, account, order, now)
            return
        who = self._who(account)
        style = self._style(leg, order.kind, account)
        rule = style["not_filled"]
        after = rule["after"]
        if after <= 0:
            order.timeout_at_ms = None
            return
        head = f"{who}: the LIMIT {order.kind} at {money(order.price)} isn't filled after {after:g} s"
        if order.rounds < rule["reprice"]:
            self._reprice(leg, account, order, now, style, head, self.last(leg.instrument))
            return
        then = rule["then"]
        if then == "keep":
            order.timeout_at_ms = None
            self._emit(leg, "note", f"{head}; it stays open as set, and nothing more is done automatically.")
            self._alert(
                leg,
                "warning",
                f"keep:{order.intent_id}",
                f"{leg.strategy_name or 'Strategy'}: {leg.label} {order.kind} not filled",
                f"{head}. It stays open as set; cancel or change it at the broker, or act from Positions.",
                account.account_id,
            )
            return
        if then == "market":
            if order.kind == "exit":
                account.market_exit = True
                self._cancel(leg, account, order, "timeout")
            else:
                self._cancel(leg, account, order, "market")
            what = "cancelling it and sending the rest at MARKET"
        elif order.kind == "entry":
            self._cancel(leg, account, order, "timeout")
            what = "cancelling what is left"
        else:
            self._cancel(leg, account, order, "unfilled")
            what = "cancelling it; what is left then needs attention"
        self._emit(
            leg,
            "note",
            f"{who}: the LIMIT {order.kind} at {money(order.price)} wasn't filled in time; {what}.",
        )
