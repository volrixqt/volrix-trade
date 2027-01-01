from __future__ import annotations

from decimal import Decimal
from typing import Any

from core.trading import protection

from ..config.manager import (
    MAX_STOP_CHANGES,
    STOP_CONFIRM_MS,
    STOP_MARKET_CHASE,
    STOP_MARKET_REFUSED,
    STOP_MODIFY_MS,
)
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import DONE, OPEN_STATES, STOP
from ..models.values import iso_ms, money, plural, whole
from . import risk


class StopOrdersMixin:
    def _sl_cfg(self, leg: Leg) -> dict[str, Any]:
        if leg.sl_cfg is None:
            leg.sl_cfg = risk.sl_order_settings(leg.execution.get("sl_order"))
        return leg.sl_cfg

    def _chase_after(self, leg: Leg) -> float:
        style = self._style(leg, "exit", None)
        return style["not_filled"]["after"] if style["type"] == "LIMIT" else STOP_MARKET_CHASE

    def _stop_retry_policy(self, leg: Leg, cancelled: bool) -> dict[str, Any]:
        rule = self._style(leg, "exit", None)["cancelled" if cancelled else "rejected"]
        return {"retries": rule["retries"], "after": rule["after"]}

    def _stop_target(self, leg: Leg, account: LegAccount | None = None) -> tuple[Decimal, Decimal] | None:
        if account is not None and account.level_out:
            return None
        index, levels = self._primary(leg, account)
        return self._stop_from(leg, index, levels)

    def _stop_from(
        self, leg: Leg, index: int | None, levels: list[dict[str, Any]]
    ) -> tuple[Decimal, Decimal] | None:
        cfg = self._sl_cfg(leg)
        if not cfg["enabled"] or leg.check != "tick" or not leg.sl.get("isSL"):
            return None
        if index is None or not 0 <= index < len(levels):
            return None
        level = levels[index]
        if level.get("isSpot") or level.get("checkOn") != "hl":
            return None
        style = self._style(leg, "exit", None)
        market = style["type"] == "MARKET"
        buffer, buffer_type = style["buffer"], style["buffer_type"]
        if market and not self._stop_market_allowed(leg):
            market, buffer, buffer_type = False, float(protection.stop_percent(leg.option_type)), "%"
        return risk.stop_prices(
            leg.exit_side, level.get("value"), buffer, buffer_type, leg.tick_size, market=market
        )

    @staticmethod
    def _stop_market_allowed(leg: Leg) -> bool:
        segment = leg.instrument.split(":")[0]
        if segment in STOP_MARKET_REFUSED:
            return False
        return not (segment in ("DELTA_FO", "NSE_FO") and leg.option_type in ("CE", "PE"))

    def _stops_on(self, leg: Leg, now: int, account: LegAccount | None = None) -> bool:
        if not self._sl_cfg(leg)["enabled"]:
            return False
        if leg.state not in OPEN_STATES or not leg.position or not leg.stop_armed:
            return False
        if leg.stop_until_ms is not None and now >= leg.stop_until_ms:
            return False
        if self._by_fill(leg) and (account is None or not account.levels):
            if account is None or account.closed_out or account.entered:
                return False
            return self._stop_from(leg, leg.primary_sl, leg.sl_levels) is not None
        return self._stop_target(leg, account) is not None

    def _sync_stops(
        self, leg: Leg, accounts: list[LegAccount] | None = None, now: int | None = None
    ) -> list[str]:
        if leg.state not in OPEN_STATES or not leg.position:
            return []
        cfg = self._sl_cfg(leg)
        if not cfg["enabled"]:
            return []
        now = self.clock() if now is None else now
        by_fill = self._by_fill(leg)
        target = None if by_fill else self._stop_target(leg)
        price = self.last(leg.instrument)
        notes: list[str] = []
        shared: list[int] = []
        for account in leg.accounts if accounts is None else accounts:
            if by_fill:
                target = self._stop_target(leg, account)
            live = account.live_stops()
            if live:
                for order in live:
                    note = self._tend_stop(leg, account, order, target, cfg, now, price)
                    if note:
                        notes.append(note)
                continue
            note = self._place_stop(leg, account, target, now, price, shared)
            if note:
                notes.append(note)
        return notes

    def _tend_stop(
        self,
        leg: Leg,
        account: LegAccount,
        order: LegOrder,
        target: tuple[Decimal, Decimal] | None,
        cfg: dict[str, Any],
        now: int,
        price: float | None,
    ) -> str | None:
        who = self._who(account)
        if order.cancel or order.chase_at_ms is not None:
            return None
        if target is None:
            self._cancel(leg, account, order, "removed")
            return (
                f"{who}: the stop-loss can't rest at the broker any more, so stop order {order.intent_id} "
                f"is cancelled and the stop is watched here"
            )
        complete = not any(not o.final for o in account.orders if o.kind != STOP)
        if complete and order.pending != account.held:
            self._cancel(leg, account, order, "replace")
            return (
                f"{who}: stop order {order.intent_id} is for {plural(order.pending, leg.unit)} but the account "
                f"holds {plural(account.held, leg.unit)}; cancelling it to place it again for the right quantity"
            )
        if not order.placed:
            return None
        want = (float(target[0]), None if target[1] is None else float(target[1]))
        again = False
        if (order.want_trigger, order.want_price) == want:
            if (
                (order.trigger_price, order.price) == want
                or order.modify_at_ms is None
                or now - order.modify_at_ms < STOP_CONFIRM_MS
            ):
                return None
            if order.change_sends >= 2:
                return self._stop_behind(leg, account, order, want)
            again = True
        if price is not None and risk.stop_crossed(order.side, price, want[0]):
            return None
        if order.modify_at_ms is not None and now < order.modify_at_ms + STOP_MODIFY_MS:
            return None
        if order.modifies >= MAX_STOP_CHANGES:
            self._cancel(leg, account, order, "replace")
            return (
                f"{who}: stop order {order.intent_id} has been changed {order.modifies} times, the most this "
                f"system makes to one order; cancelling it to place it again at trigger {money(want[0])}"
            )
        order.modifies += 1
        order.modify_at_ms = now
        order.change_sends = order.change_sends + 1 if again else 1
        order.want_trigger, order.want_price = want
        self._send_stop_modify(account, order)
        repeat = " again because the engine doesn't show the last change yet" if again else ""
        limit = f", limit {money(want[1])}" if want[1] is not None else ""
        return (
            f"{who}: moving stop order {order.intent_id} to trigger {money(want[0])}{limit}"
            f"{repeat} (change {order.modifies} of {MAX_STOP_CHANGES})"
        )

    def _stop_behind(
        self, leg: Leg, account: LegAccount, order: LegOrder, want: tuple[float, float]
    ) -> str | None:
        key = f"stopbehind:{order.intent_id}"
        if key in leg.alerts:
            return None
        who = self._who(account)
        text = (
            f"{who}: the broker's stop order {order.intent_id} is behind the stop held here: the stop here is "
            f"at trigger {money(want[0])}, but the order's trigger is still {money(order.trigger_price)} after "
            f"the change was sent twice; the watch here acts at the stop held here, and the next move of the "
            f"stop tries again"
        )
        self._alert(
            leg,
            "warning",
            key,
            f"{leg.strategy_name or 'Strategy'}: {leg.label} broker stop order is behind in {who}",
            text + ".",
            account.account_id,
        )
        return text

    def _place_stop(
        self,
        leg: Leg,
        account: LegAccount,
        target: tuple[Decimal, Decimal] | None,
        now: int,
        price: float | None,
        shared: list[int],
        by_hand: bool = False,
    ) -> str | None:
        if target is None or not (leg.stop_armed or by_hand):
            return None
        if leg.stop_until_ms is not None and now >= leg.stop_until_ms:
            return None
        if account.closed_out or account.stop_watching or account.held <= 0 or account.limit_wait == "cancel":
            return None
        if any(not o.final for o in account.orders):
            return None
        if account.stop_retry_at_ms is not None and now < account.stop_retry_at_ms:
            return None
        trigger, limit = float(target[0]), None if target[1] is None else float(target[1])
        if price is None or risk.stop_crossed(leg.exit_side, price, trigger):
            return None
        retry = account.stop_retry_at_ms is not None
        if shared:
            n = shared[0]
        else:
            leg.counters["s"] = leg.counters.get("s", 0) + 1
            n = leg.counters["s"]
            shared.append(n)
        stamp = iso_ms(now)
        order = LegOrder(
            intent_id=f"lg.{leg.uid}.s{n}.{account.account_id}",
            kind=STOP,
            side=leg.exit_side,
            lots=account.held,
            order_type="SL" if limit is not None else "SL_M",
            price=limit,
            reference_price=price,
            sent_at=stamp,
            updated_at=stamp,
            attempt=len(account.stops()) + 1,
            trigger_price=trigger,
            want_trigger=trigger,
            want_price=limit,
            until_ms=leg.stop_until_ms,
        )
        account.orders.append(order)
        account.stop_retry_at_ms = None
        self._dispatch(leg, account, order)
        what = "placed the stop order again" if retry else "placed a stop order"
        tail = f"limit {money(limit)}" if limit is not None else "at market once triggered"
        return (
            f"{self._who(account)}: {what} {order.intent_id}: {order.side} {plural(order.lots, leg.unit)} "
            f"at trigger {money(trigger)}, {tail}"
        )

    def _op_account_stop(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        account = self._account(leg, request)
        who = self._who(account)
        now = self.clock()
        if not self._sl_cfg(leg)["enabled"]:
            raise LegError(f"Broker stop orders are off for {leg.label}.")
        if leg.state not in OPEN_STATES or not leg.position:
            raise LegError(f"{leg.label} isn't open, so no stop order is placed.")
        if self._stop_from(leg, leg.primary_sl, leg.sl_levels) is None and not self._by_fill(leg):
            raise LegError(f"The stop-loss of {leg.label} can't rest at a broker; it is watched here only.")
        if account.closed_out:
            raise LegError(f"{who} is already out of {leg.label}.")
        if account.held <= 0:
            raise LegError(f"{who} holds nothing in {leg.label}.")
        if account.live_stops():
            raise LegError(f"{who} already has a stop order working in {leg.label}.")
        if account.stop_retry_at_ms is not None:
            raise LegError(f"{who} already has a stop order due in {leg.label}.")
        if any(not o.final for o in account.orders):
            raise LegError(f"{who} has an order in flight in {leg.label}; try again once it is done.")
        target = self._stop_target(leg, account)
        if target is None:
            raise LegError(f"The stop-loss of {leg.label} can't rest at a broker; it is watched here only.")
        if leg.stop_until_ms is not None and now >= leg.stop_until_ms:
            raise LegError(f"The session has ended for {leg.label}, so a stop order can't be placed now.")
        price = self.last(leg.instrument)
        if price is None:
            raise LegError(f"No live price for {leg.symbol or leg.instrument}: it isn't in the data stream.")
        if risk.stop_crossed(leg.exit_side, price, float(target[0])):
            raise LegError(
                f"The price {money(price)} is already at or past the stop {money(float(target[0]))}; the watch "
                f"here exits {who}."
            )
        account.stop_rejects = 0
        account.stop_cancels = 0
        account.stop_watching = False
        note = self._place_stop(leg, account, target, now, price, [], by_hand=True)
        if note is None:
            raise LegError(f"{who}'s stop order couldn't be placed in {leg.label}.")
        self._emit(leg, "account", f"Stop order placed again by hand. {note}.")
        return {"ok": True, "leg": leg}

    def _op_stops(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        if not strategy_id:
            raise LegError("Give the strategy_id for the stop orders.")
        until = request.get("until_ms")
        if until is not None:
            until = whole(until, "until_ms", 0)
            self.stop_until[strategy_id] = max(until, self.stop_until.get(strategy_id, 0))
        now = self.clock()
        touched = []
        for leg in self._strategy_legs(strategy_id):
            if leg.archived or leg.state == DONE:
                continue
            touched.append(leg)
            previous = leg.stop_until_ms
            leg.stop_until_ms = None if leg.gtc else until
            if not self._sl_cfg(leg)["enabled"]:
                continue
            armed = leg.stop_armed
            leg.stop_armed = True
            notes = self._sync_stops(leg, now=now)
            if previous == leg.stop_until_ms and armed == leg.stop_armed and not notes:
                continue
            if notes:
                text = "New session: " + "; ".join(notes)
            else:
                text = "New session: the stop orders' session end is updated; a missing one is placed as soon as it can be"
            self._emit(leg, "note", text + ".")
        return {"ok": True, "legs": touched}
