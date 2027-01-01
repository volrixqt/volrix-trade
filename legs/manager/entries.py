from __future__ import annotations

import logging
from typing import Any

from ..config.manager import ADD_MANY_MAX, HEDGE_NOT_FILLED, HEDGE_WAIT_MS, STALE_MS
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import AP, DONE, NP, OPEN_STATES, WT
from ..models.values import iso_ms, money, ms_of, plural, seconds
from . import risk
from .risk import RuleInvalid

log = logging.getLogger("volrix.legs")


class EntryMixin:
    def _trigger(self, leg: Leg, price: float) -> None:
        trigger = leg.wait_trigger or {}
        word = "rose to" if trigger.get("direction") == "up" else "fell to"
        self._enter(
            leg,
            price,
            "triggered",
            f"Wait trigger {money(trigger.get('value'))} hit: price {word} {money(price)}",
            base=price,
        )

    def _enter(
        self,
        leg: Leg,
        price: float,
        kind: str,
        lead: str,
        base: float | None = None,
        hedge: tuple[str, ...] = (),
    ) -> None:
        now = self.clock()
        leg.wait_trigger = None
        leg.entry_price = price
        leg.entry_at = iso_ms(now)
        leg.position = True
        leg.open_lots = leg.lots
        missing = self._levels_base(leg, price, base)
        self._levels(leg)
        leg.state = AP if (leg.sl.get("isSL") or leg.target.get("isTarget")) else NP
        accounts = self._new_accounts(leg)
        leg.accounts = [a for a in accounts if self._halted(a.account_id) is None] or accounts
        leg.counters["e"] += 1
        n = leg.counters["e"]
        delay_ms = self._delay_ms(leg, "entry")
        held = 0
        for account in leg.accounts:
            wait_ms = self._hedge_delay(leg, account.account_id, hedge, delay_ms) if hedge else delay_ms
            order = self._send(leg, account, "entry", account.lots, n, price, delay_ms=wait_ms)
            if wait_ms != delay_ms:
                held += 1
                self._hold_for_hedge(leg, account, order, hedge, self.clock() + delay_ms)
        self._reindex(leg)
        orders = sum(1 for a in leg.accounts if a.orders)
        source = ""
        if leg.levels_base is not None and leg.levels_base != price:
            source = f"; stop and target from the 1-minute close {money(leg.levels_base)}"
        hedged = (
            f"; hedge first: the entry in {plural(held, 'accounts')} waits for the BUY legs there to fill "
            f"(at most {seconds(delay_ms + HEDGE_WAIT_MS)})"
            if held
            else ""
        )
        self._emit(
            leg,
            kind,
            f"{lead}. Entered {leg.entry_side} {plural(leg.lots, leg.unit)} of {leg.symbol or leg.instrument} "
            f"at {money(price)} (reference){source}; {self._accounts_text(leg, orders, delay_ms)}{hedged}.",
        )
        spot = any(level.get("isSpot") for level in leg.sl_levels + leg.target_levels)
        notes = []
        if "price" in missing and (leg.sl.get("isSL") or leg.target.get("isTarget")):
            notes.append(
                f"No closed 1-minute candle of today for {leg.symbol or leg.instrument} yet, so its stop and "
                f"target are worked out from the live price {money(price)}"
            )
        if "spot" in missing and spot:
            notes.append(
                f"No closed 1-minute candle of today for the underlying yet, so the spot stop and target are "
                f"worked out from the live spot {money(leg.entry_spot)}"
            )
        if notes:
            self._emit(leg, "note", "; ".join(notes) + ".")

    @staticmethod
    def _new_accounts(leg: Leg) -> list[LegAccount]:
        return [
            LegAccount(
                account_id=int(a["account_id"]),
                multiplier=int(a.get("multiplier") or 1),
                lots=leg.lots * int(a.get("multiplier") or 1),
                leverage=a.get("leverage") or None,
            )
            for a in leg.execution.get("accounts") or []
        ]

    def _entered_unrecorded(self, leg: Leg, price: float | None, at: Any) -> bool:
        price = price if price is not None else self.last(leg.instrument)
        if price is None:
            return False
        leg.wait_trigger = None
        leg.entry_price = price
        leg.entry_at = str(at) if at else iso_ms(self.clock())
        leg.position = True
        leg.open_lots = leg.lots
        self._levels_base(leg, price, price)
        self._levels(leg)
        leg.state = AP if (leg.sl.get("isSL") or leg.target.get("isTarget")) else NP
        leg.accounts = self._new_accounts(leg)
        self._reindex(leg)
        return True

    def _enter_unsent(self, leg: Leg, n: int, created_at: Any) -> None:
        unsent = [
            a
            for a in leg.accounts
            if not a.orders and f"lg.{leg.uid}.e{n}.{a.account_id}" not in self.engine_orders
        ]
        if not unsent:
            return
        names = ", ".join(self._who(a) for a in unsent)
        decided = ms_of(created_at)
        age = None if decided is None else self.clock() - decided
        if age is not None and age <= STALE_MS:
            for account in unsent:
                self._send(leg, account, "entry", account.lots, n, self.last(leg.instrument))
            self._emit(
                leg,
                "note",
                f"{names}: sent entry order e{n} again, because the leg handler stopped before it recorded "
                "whether it was sent; the engine takes an order id only once.",
            )
            return
        when = "at an unknown time" if age is None else f"{seconds(age)} ago"
        for account in unsent:
            account.error = f"The entry was decided {when} and was never sent here; it isn't sent late."
        self._alert(
            leg,
            "error",
            "entry",
            f"{leg.strategy_name or 'Strategy'}: {leg.label} didn't enter {plural(len(unsent), 'accounts')}",
            f"{names}: the entry was decided {when}, and the leg handler stopped before sending it there. It isn't "
            "sent late. The leg stays open in the other accounts; retry from Positions.",
            unsent[0].account_id if len(unsent) == 1 else None,
        )

    def _levels_base(self, leg: Leg, price: float, base: float | None) -> set[str]:
        if self._by_fill(leg):
            leg.levels_base = None
            leg.entry_spot = self.last(leg.underlying)
            return set()
        missing = set()
        if base is None:
            base = self.recent_close(leg.instrument)
            if base is None:
                base = price
                missing.add("price")
        leg.levels_base = base
        leg.entry_spot = self.recent_close(leg.underlying)
        if leg.entry_spot is None:
            leg.entry_spot = self.last(leg.underlying)
            if leg.underlying:
                missing.add("spot")
        return missing

    def _accounts_text(self, leg: Leg, count: int, delay_ms: int = 0) -> str:
        if delay_ms:
            return f"sending orders to {plural(count, 'accounts')} in {seconds(delay_ms)}"
        return f"sending orders to {plural(count, 'accounts')}"

    def _entry_at_market(self, leg: Leg, account: LegAccount, order: LegOrder) -> str:
        who = self._who(account)
        text = f"{who}: the LIMIT entry was cancelled with {plural(order.filled, leg.unit)} filled"
        if leg.state not in OPEN_STATES or account.closed_out:
            return f"{text}; the leg is no longer open, so nothing more is entered"
        lots = self._entry_missing(leg, account)
        if lots <= 0:
            return f"{text}; nothing is missing"
        sent = ms_of(order.sent_at)
        wait_ms = int(self._style(leg, "entry", account)["not_filled"]["after"] * 1000)
        if sent is not None and self.clock() - sent > wait_ms + STALE_MS:
            account.error = f"The entry was decided {seconds(self.clock() - sent)} ago and never filled; it isn't sent late"
            return (
                f"{text}; the entry was decided {seconds(self.clock() - sent)} ago, so the remaining "
                f"{plural(lots, leg.unit)} isn't sent late at MARKET"
            )
        leg.counters["e"] += 1
        self._send(
            leg,
            account,
            "entry",
            lots,
            leg.counters["e"],
            self.last(leg.instrument),
            attempt=order.attempt + 1,
            market=True,
        )
        return f"{text}; sent the remaining {plural(lots, leg.unit)} at MARKET"

    def _cut_entries(self, leg: Leg, account: LegAccount, lots: int) -> tuple[int, int]:
        left = lots
        reduced = cut = 0
        for order in account.entries():
            if left <= 0:
                break
            if order.final:
                continue
            if order.scheduled:
                take = min(left, order.lots)
                order.lots -= take
                account.exit_goal -= take
                if order.lots == 0:
                    self._drop(
                        order, "CANCELLED", "Not sent: the partial exit left nothing to enter.", "dropped"
                    )
                reduced += take
                left -= take
                continue
            if (
                order.order_type != "LIMIT"
                or order.protection is not None
                or order.cancel not in (None, "cut")
            ):
                continue
            take = min(left, order.pending - order.cut)
            if take <= 0:
                continue
            order.cut += take
            left -= take
            cut += take
            if order.cancel is None:
                self._cancel(leg, account, order, "cut")
        return reduced, cut

    def _settle_cut(self, account: LegAccount, order: LegOrder) -> int:
        absorbed = min(order.cut, max(order.lots - order.filled, 0))
        account.exit_goal -= absorbed
        order.cut = 0
        return absorbed

    def _entry_after_cut(self, leg: Leg, account: LegAccount, order: LegOrder, absorbed: int) -> str:
        who = self._who(account)
        text = (
            f"{who}: the LIMIT entry was cancelled with {plural(order.filled, leg.unit)} filled, so "
            f"{plural(absorbed, leg.unit)} of the partial exit {'is' if absorbed == 1 else 'are'} never entered"
        )
        if leg.state not in OPEN_STATES or account.closed_out:
            return f"{text}; the leg is no longer open, so nothing more is entered"
        lots = self._entry_missing(leg, account)
        if lots <= 0:
            return f"{text}; nothing more is needed"
        price = self.last(leg.instrument)
        leg.counters["e"] += 1
        sent = self._send(
            leg,
            account,
            "entry",
            lots,
            leg.counters["e"],
            price if price is not None else leg.entry_price,
            attempt=order.attempt,
        )
        how = f"LIMIT at {money(sent.price)}" if sent.order_type == "LIMIT" else "MARKET"
        return f"{text}; sent a new entry for the remaining {plural(lots, leg.unit)} at {how}"

    def _entry_missing(self, leg: Leg, account: LegAccount, exclude: LegOrder | None = None) -> int:
        pending = sum(o.pending for o in account.entries() if o is not exclude)
        return leg.open_lots * account.multiplier - (
            account.entered + pending - max(account.exit_goal, account.exited)
        )

    def _check_entry_failure(self, leg: Leg) -> bool:
        if leg.state not in OPEN_STATES or not leg.accounts:
            return False
        if any(not o.final for a in leg.accounts for o in a.entries()):
            return False
        if not all(a.entries() or a.error for a in leg.accounts):
            return False
        if any(a.entered > 0 for a in leg.accounts):
            failed = [a for a in leg.accounts if a.entered == 0 and a.error]
            if failed:
                names = ", ".join(self._who(a) for a in failed)
                self._alert(
                    leg,
                    "error",
                    "entry",
                    f"{leg.strategy_name or 'Strategy'}: {leg.label} entry failed in {plural(len(failed), 'accounts')}",
                    f"{names}: {failed[0].error} The leg stays open in the other accounts; retry from Positions.",
                    failed[0].account_id if len(failed) == 1 else None,
                )
            return False
        now = self.clock()
        reasons = [a.error for a in leg.accounts if a.error]
        leg.state = DONE
        leg.position = False
        leg.exit_reason = "rejected"
        leg.exit_remark = reasons[0] if reasons else "No account got an entry fill."
        leg.exit_at = iso_ms(now)
        leg.open_lots = 0
        self._reindex(leg)
        self._alert(
            leg,
            "error",
            "failed",
            f"{leg.strategy_name or 'Strategy'}: {leg.label} entry rejected",
            f"No account got a fill: {leg.exit_remark}",
            leg.accounts[0].account_id if len(leg.accounts) == 1 else None,
        )
        return True

    def _start(
        self, leg: Leg, price: float, kind: str, lead: str, *, wait: bool, hedge: tuple[str, ...] = ()
    ) -> None:
        self.legs[leg.uid] = leg
        if self.entering is not None:
            self.entering.add(leg.uid)
        self._track_latest(leg)
        if wait:
            leg.wait_trigger = risk.wait_trigger(leg.wait, price)
            leg.state = WT
            self._reindex(leg)
            trigger = leg.wait_trigger
            word = "rises to" if trigger["direction"] == "up" else "falls to"
            self._emit(
                leg,
                "waiting",
                f"{lead}. Waiting to {leg.entry_side.lower()} {plural(leg.lots, leg.unit)} of "
                f"{leg.symbol or leg.instrument} until the price {word} {money(trigger['value'])} "
                f"(now {money(price)}).",
            )
            return
        self._enter(leg, price, kind, lead, hedge=hedge)

    def _op_add(self, request: dict[str, Any]) -> dict[str, Any]:
        leg, price = self._add_leg(self._stamped(request.get("leg"), request))
        return {"ok": True, "leg": leg, "price": price}

    def _op_add_many(self, request: dict[str, Any], refused: list[str | None] | None = None) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        items = request.get("legs")
        if not strategy_id:
            raise LegError("Say which strategy is adding the legs (strategy_id).")
        if not isinstance(items, list) or not items:
            raise LegError("The add_many request has no legs.")
        if len(items) > ADD_MANY_MAX:
            raise LegError(f"At most {ADD_MANY_MAX} legs can be added in one request.")
        refused = refused or []
        hedge = self._hedge_first(request, items)
        buys: list[str] = []
        unhedged = False
        results: list[dict[str, Any]] = [{}] * len(items)
        for index in self._hedge_order(items) if hedge else range(len(items)):
            data = items[index]
            problem = refused[index] if index < len(refused) else None
            buying = hedge and self._entering_side(data) == "buy"
            if not problem and unhedged and self._unhedged_sell(data):
                problem = HEDGE_NOT_FILLED
            if problem:
                results[index] = {"ok": False, "error": problem}
                unhedged = unhedged or buying
                continue
            try:
                if isinstance(data, dict):
                    if str(data.get("strategy_id") or strategy_id) != strategy_id:
                        raise LegError("A strategy can only add legs to itself.")
                    data = {**data, "strategy_id": strategy_id}
                leg, price = self._add_leg(self._stamped(data, request), tuple(buys))
            except (LegError, RuleInvalid) as exc:
                results[index] = {"ok": False, "error": exc.message}
                unhedged = unhedged or buying
                continue
            except Exception as exc:
                log.exception("legs.rpc add_many: leg %d failed", index)
                results[index] = {"ok": False, "error": f"The leg handler failed on add ({type(exc).__name__})."}
                unhedged = unhedged or buying
                continue
            if hedge and leg.side == "buy" and leg.state != WT:
                buys.append(leg.uid)
            results[index] = {"ok": True, "leg": leg, "price": price}
        return {"ok": True, "results": results}

    @staticmethod
    def _stamped(data: Any, request: dict[str, Any]) -> Any:
        if not isinstance(data, dict):
            return data
        return {**data, "strategy_uid": str(request.get("strategy_uid") or "")}

    def _add_leg(self, data: Any, hedge: tuple[str, ...] = ()) -> tuple[Leg, float]:
        if not isinstance(data, dict):
            raise LegError("The add request has no leg.")
        leg = self._build(data)
        self._refuse_halted(leg)
        latest = self._latest(leg.strategy_id, leg.leg_id)
        if latest is not None and latest.state != DONE:
            state = "waiting" if latest.state == WT else "open"
            raise LegError(f"Leg {latest.label} is still {state}; exit it before adding it again.")
        leg.cycle = latest.cycle + 1 if latest is not None else 1
        price = self._price_for(leg.instrument, leg.symbol or leg.instrument)
        if leg.wait.get("isWT"):
            self._fresh_anchor(leg)
        self._start(
            leg, price, "added", f"{leg.label} added ({leg.remark})", wait=bool(leg.wait.get("isWT")), hedge=hedge
        )
        return leg, price

    @staticmethod
    def _reentry_request(old: Leg, allowed: Any) -> dict[str, Any]:
        data = old.request()
        if not isinstance(allowed, list):
            return data
        ids = set()
        for item in allowed:
            value = item.get("account_id") if isinstance(item, dict) else item
            if isinstance(value, int) and not isinstance(value, bool):
                ids.add(value)
        listed = data["execution"].get("accounts") or []
        data["execution"]["accounts"] = [
            item for item in listed if isinstance(item, dict) and item.get("account_id") in ids
        ]
        if not data["execution"]["accounts"]:
            raise LegError(
                f"None of {old.label}'s accounts is still enabled for the strategy, so it can't be re-entered."
            )
        return data

    def _fresh_anchor(self, leg: Leg) -> None:
        age = self.stale_while_open(leg.instrument)
        if age is not None:
            raise LegError(
                f"The last price for {leg.symbol or leg.instrument} is {seconds(age)} old while its market is "
                "open, so the wait trigger can't be set from it; add the leg again once prices flow."
            )

    def _op_reenter(self, request: dict[str, Any]) -> dict[str, Any]:
        old = self._leg(request)
        if old.state != DONE:
            raise LegError(f"{old.label} is still open; exit it before re-entering.")
        latest = self._latest(old.strategy_id, old.leg_id)
        if latest is not None and latest is not old and latest.state != DONE:
            raise LegError(f"{old.label} already has a newer cycle that is still open.")
        newest = latest if latest is not None else old
        if newest.archived:
            raise LegError(
                f"{old.label} belongs to an earlier run of the strategy, so it can't be re-entered."
            )
        if newest.ended:
            raise LegError(f"The strategy has already ended {old.label}, so it can't be re-entered.")
        now = self.clock()
        if old.expiry_exit_at_ms and now >= old.expiry_exit_at_ms:
            raise LegError(f"{old.label} is past its expiry cutoff, so it can't be re-entered.")
        if old.session_exit_at_ms and now >= old.session_exit_at_ms:
            raise LegError(f"The session is over for {old.label}, so it can't be re-entered.")
        leg = self._build(self._reentry_request(old, request.get("accounts")))
        self._refuse_halted(leg)
        known = [other.stop_until_ms for other in self._strategy_legs(old.strategy_id)]
        known.append(self.stop_until.get(old.strategy_id))
        known = [value for value in known if value is not None]
        leg.stop_until_ms = max(known) if known and not leg.gtc else None
        leg.cycle = (latest.cycle if latest is not None else old.cycle) + 1
        price = self._price_for(leg.instrument, leg.symbol or leg.instrument)
        self._start(leg, price, "reentry", f"{leg.label} re-entered by hand (cycle {leg.cycle})", wait=False)
        return {"ok": True, "leg": leg, "price": price}
