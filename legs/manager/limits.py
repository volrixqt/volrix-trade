from __future__ import annotations

import logging
from typing import Any

from core.messaging.messaging import LEG_EVENT
from core.trading.orders import CASH_SEGMENTS, ENGINE_RESTARTED

from ..config.manager import (
    CALENDAR_WAIT_MS,
    LIMIT_CANCEL_WAIT_MS,
    LIMIT_CONFIRM_MS,
    LIMIT_HEDGE_WARN_MS,
    LIMIT_MAX_SPREAD,
    LIMIT_PRICE_WAIT_MS,
)
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.limit import CLOSES_UID, COUNT_FROM, ENTRY, MAX_LOSS, MAX_PROFIT, AccountLimit, limit_name
from ..models.order import LegOrder
from ..models.states import CURRENCY_SIGNS, DONE, EXIT_SIDE, OPEN_STATES, WT
from ..models.values import iso_ms, ms_of, plural, whole

log = logging.getLogger("volrix.legs")

LIMIT_FIELDS = (
    "max_loss",
    "max_profit",
    "currency",
    "usd_inr",
    "count_from",
    "moved_day",
    "moved_stop",
    "moved_target",
)


class LimitsMixin:
    """Max loss and max target per account.

    The leg handler decides and acts in one synchronous step: it marks the account as stopped, cancels its
    entries and sends its exits before any other request or price is handled. Every entry goes through this
    process, so none can slip in between.

    Each position gets one exit. If it fails, the position is left alone and the user is told: sending it again
    could sell twice, and only the user can see what the broker really holds.
    """

    def restore_limits(self, stored: list[dict[str, Any]], listed: list[dict[str, Any]] | None) -> None:
        for data in stored:
            if data.get("uid") == CLOSES_UID:
                self.restore_closes(data)
                continue
            try:
                limit = AccountLimit.from_snapshot(data)
            except (KeyError, TypeError, ValueError):
                log.exception("Couldn't restore the limits of account %s", data.get("account_id"))
                continue
            self.limits[limit.account_id] = limit
        if listed is None:
            return
        for data in listed:
            try:
                account_id = int(data["account_id"])
                if account_id not in self.limits:
                    self.limits[account_id] = AccountLimit.from_snapshot(data)
                    self._save_limit(self.limits[account_id])
            except (KeyError, TypeError, ValueError):
                log.exception("Couldn't read an account's limits from the backend")
        self._configure_limits(listed)

    def _configure_limits(self, listed: list[dict[str, Any]]) -> None:
        wanted: dict[int, dict[str, Any]] = {}
        for data in listed:
            if isinstance(data, dict):
                wanted[whole(data.get("account_id"), "account_id")] = data
        for account_id, limit in list(self.limits.items()):
            if account_id not in wanted and limit.configure({}):
                self._save_limit(limit)
        for account_id, data in wanted.items():
            limit = self.limits.get(account_id) or AccountLimit(account_id)
            self.limits[account_id] = limit
            if limit.configure(data):
                limit.breach = None
                self._save_limit(limit)

    def _save_limit(self, limit: AccountLimit) -> None:
        if self.on_limit is not None:
            self.on_limit(limit.snapshot())

    def _halted(self, account_id: int) -> AccountLimit | None:
        limit = self.limits.get(account_id)
        return limit if limit is not None and limit.halt is not None else None

    def _halt_name(self, limit: AccountLimit) -> str:
        return limit_name(limit.halt["kind"], limit.halt.get("moved"))

    def _limit_text(self, limit: AccountLimit, kind: str, day: str) -> str:
        level, moved = limit.level(kind, day)
        return f"{limit_name(kind, moved)} of {self._limit_money(limit, level if moved else abs(level))}"

    def _halted_text(self, limit: AccountLimit) -> str:
        return (
            f"Account {limit.account_id} hit its {self._halt_name(limit)} for the day, so it takes no "
            "new entries"
        )

    def _refuse_halted(self, leg: Leg) -> None:
        listed = leg.execution.get("accounts") or []
        halted = [limit for item in listed if (limit := self._halted(item["account_id"])) is not None]
        if halted and len(halted) == len(listed):
            raise LegError(f"{'; '.join(self._halted_text(limit) for limit in halted)}.")

    def _limit_money(self, limit: AccountLimit, value: float) -> str:
        return f"{'-' if value < 0 else ''}{CURRENCY_SIGNS[limit.currency]}{abs(value):,.2f}"

    def _today(self, now: int) -> str:
        return self._ist_day(now).isoformat()

    def _mark(self, key: str) -> float | None:
        if key in self.mark_over:
            return self.mark_over[key]
        if key in self.open_marks:
            return self.open_marks[key][0]
        price = self.last(key)
        if price is None:
            price = self.marks.get(key, self.saved_marks.get(key))
        if price is None and key in self.day_closes:
            return self.day_closes[key][0]
        return price

    def unmarked(self) -> list[str]:
        keys = {
            leg.instrument: None
            for leg in self.legs.values()
            if self.last(leg.instrument) is None and any(a.held for a in leg.accounts)
        }
        return list(keys)

    def _counts_today(self, leg: Leg, account: LegAccount, day: str) -> bool:
        if account.held or account.busy:
            return True
        left = max((ms_of(o.updated_at) or 0 for o in account.orders if o.kind in EXIT_SIDE and o.filled), default=0)
        left = max(left, ms_of(account.flat_at) or 0 if account.flat else 0) or ms_of(leg.exit_at) or leg.updated_ms
        return bool(left) and self._today(left) == day

    def _leg_account_pnl(self, leg: Leg, account: LegAccount) -> float | None:
        entry = account.entry_avg if account.entry_avg is not None else leg.entry_price
        if entry is None:
            return 0.0
        total = 0.0
        for order in account.orders:
            if order.kind in EXIT_SIDE and order.filled:
                out = order.average_price if order.average_price is not None else leg.exit_price
                if out is not None:
                    total += (out - entry) * order.filled
        if account.flat and (out := self._flat_price(leg, account)) is not None:
            total += (out - entry) * account.flat
        held = account.held
        if held:
            price = self._mark(leg.instrument)
            if price is None:
                return None
            total += (price - entry) * held
        return total * leg.lot_size * leg.sign

    def _counted_pnl(self, leg: Leg, account: LegAccount, count_from: str, now: int) -> float | None:
        if count_from == ENTRY:
            return self._leg_account_pnl(leg, account)
        return self._leg_account_day_pnl(leg, account, now)

    def _limit_pnl(self, limit: AccountLimit, now: int, count_from: str | None = None) -> float | None:
        count_from = count_from or limit.count_from
        day = self._today(now)
        total = limit.offsets.get(count_from, 0.0) if limit.offset_day == day else 0.0
        for leg in self.legs.values():
            account = leg.account(limit.account_id)
            if account is None or not account.entered or not self._counts_today(leg, account, day):
                continue
            amount = self._counted_pnl(leg, account, count_from, now)
            if amount is None:
                return None
            total += amount * limit.factor(leg.currency)
        return total

    def _add_offsets(self, limit: AccountLimit, day: str, amounts: dict[str, float]) -> None:
        if not any(amounts.values()):
            return
        if limit.offset_day != day:
            limit.offset_day, limit.offsets = day, {}
        for name, amount in amounts.items():
            limit.offsets[name] = limit.offsets.get(name, 0.0) + amount
        self._save_limit(limit)

    def _keep_pnl(self, leg: Leg) -> None:
        now = self.clock()
        day = self._today(now)
        for account in leg.accounts:
            limit = self.limits.get(account.account_id)
            if limit is None or not account.entered or not self._counts_today(leg, account, day):
                continue
            factor = limit.factor(leg.currency)
            if self._leg_account_day_pnl(leg, account, now) is None:
                self._settle_close(leg.instrument)
            amounts = {name: self._counted_pnl(leg, account, name, now) for name in COUNT_FROM}
            self._add_offsets(limit, day, {name: (amount or 0.0) * factor for name, amount in amounts.items()})

    def _check_limits(self, now: int) -> None:
        for limit in list(self.limits.values()):
            try:
                if limit.halt is None:
                    self._watch_limit(limit, now)
                else:
                    self._enforce_limit(limit, now)
                    self._end_halt(limit, now)
            except Exception:
                log.exception("Checking the limits of account %s failed", limit.account_id)

    def _limit_open(self, key: str, now: int, cache: dict[str, bool]) -> bool:
        """Whether the contract can be traded. Until the market calendar arrives after a start, no market counts as
        open: the built-in one doesn't know every holiday, and an exit is sent only once."""
        if not self.calendar_ready and now - self.calendar_since_ms < CALENDAR_WAIT_MS:
            return False
        return self._market_open(key.split(":")[0], now, cache)

    def _marked_at(self, key: str) -> tuple[float, int] | None:
        found = self.prices.get(key)
        if found is not None:
            return found
        mark = self.marks.get(key, self.saved_marks.get(key))
        return None if mark is None else (mark, 0)

    def _note_marks(self, now: int) -> None:
        """Keeps the last price each held contract had while its market was open. Prices outside market hours (the
        pre-open, or a late correction) can't be traded at, so they neither hit a limit nor hide one."""
        cache: dict[str, bool] = {}
        marks: dict[str, tuple[float, int]] = {}
        firsts: dict[str, tuple[float | None, int, int]] = {}
        for leg in self.legs.values():
            key = leg.instrument
            if key in marks or not any(a.held for a in leg.accounts):
                continue
            segment = key.split(":")[0]
            open_now = self._limit_open(key, now, cache)
            if not open_now:
                self.shut_ms[segment] = now
            kept, found = self.open_marks.get(key), self._marked_at(key)
            if found is not None and (
                kept is None
                or kept[1] == found[1] == 0
                or (open_now and found[1] > self.shut_ms.get(segment, 0))
            ):
                if kept is None or kept[0] != found[0]:
                    firsts[key] = (None if kept is None else kept[0], found[1], now)
                kept = found
            if kept is not None:
                marks[key] = kept
                firsts.setdefault(key, self.mark_firsts.get(key, (None, kept[1], now)))
        self.open_marks, self.mark_firsts = marks, firsts

    def _watch_limit(self, limit: AccountLimit, now: int) -> None:
        day = self._today(now)
        if not limit.active(day):
            return
        pnl = self._limit_pnl(limit, now)
        if pnl is None:
            limit.breach = None
            return
        kind = limit.breached(pnl, day)
        if kind is None:
            limit.breach = None
            return
        if limit.breach != kind:
            limit.breach = kind
            limit.breach_since_ms = now
            return
        if now - limit.breach_since_ms < LIMIT_CONFIRM_MS:
            return
        if self._breach_confirmed(limit, kind, now):
            self._halt_account(limit, kind, pnl, now)

    def _breach_confirmed(self, limit: AccountLimit, kind: str, now: int) -> bool:
        """Whether the limit is still passed if any one contract's last price is wrong.

        For each contract in turn, the trade before the last one or the bid and ask must still pass the limit. The
        same last price repeated with new quotes isn't a second trade. Without usable quotes a repeated price is
        accepted, and so is one that stands for LIMIT_PRICE_WAIT_MS, because a contract that rarely trades may never
        get a second one.
        """
        cache: dict[str, bool] = {}
        checked: set[str] = set()
        for leg in self.legs.values():
            key, account = leg.instrument, leg.account(limit.account_id)
            if account is None or not account.held or key in checked or key not in self.open_marks:
                continue
            checked.add(key)
            price, at = self.open_marks[key]
            before, first, since = self.mark_firsts[key]
            if before is None:
                before = self.day_closes[key][0] if key in self.day_closes else account.entry_avg or leg.entry_price
            others = [before if before is not None else price]
            if not self._limit_open(key, now, cache):
                if at != first or (at == 0 and self.calendar_ready):
                    continue
            elif (quote := self._fair_price(key)) is not None:
                others.append(quote)
            elif at != first or now - since >= LIMIT_PRICE_WAIT_MS:
                continue
            if not any(self._breached_at(limit, kind, {key: other}, now) for other in others):
                return False
        return True

    def _fair_price(self, key: str) -> float | None:
        bid, ask = self.touch(key, "SELL"), self.touch(key, "BUY")
        if bid is None or ask is None or ask < bid:
            return None
        middle = (bid + ask) / 2
        return middle if ask - bid <= middle * LIMIT_MAX_SPREAD else None

    def _breached_at(self, limit: AccountLimit, kind: str, prices: dict[str, float], now: int) -> bool:
        self.mark_over = prices
        try:
            pnl = self._limit_pnl(limit, now)
        finally:
            self.mark_over = {}
        return pnl is not None and limit.breached(pnl, self._today(now)) == kind

    def _halt_account(self, limit: AccountLimit, kind: str, pnl: float, now: int) -> None:
        day = self._today(now)
        level, moved = limit.level(kind, day)
        limit.breach = None
        limit.halt = {
            "ref": f"{limit.account_id}.{now}",
            "kind": kind,
            "day": day,
            "at": iso_ms(now),
            "pnl": round(pnl, 2),
            "limit": level if moved else abs(level),
            "moved": moved,
            "currency": limit.currency,
            "count_from": limit.count_from,
        }
        log.warning(
            "Account %s: P&L %s reached its %s; stopping it",
            limit.account_id,
            self._limit_money(limit, pnl),
            self._limit_text(limit, kind, day),
        )
        self._save_limit(limit)
        self._limit_event(limit, "hit", limit.halt)
        self._enforce_limit(limit, now)

    def _limit_event(self, limit: AccountLimit, kind: str, halt: dict[str, Any]) -> None:
        self.outbox.append(
            (
                LEG_EVENT.format(strategy_id=f"account-{limit.account_id}"),
                {
                    "type": "account_limit",
                    "kind": kind,
                    "account_id": limit.account_id,
                    "halt": dict(halt),
                    "at": iso_ms(self.clock()),
                },
                f"al:{halt['ref']}:{kind}",
            )
        )

    def _enforce_limit(self, limit: AccountLimit, now: int) -> None:
        cache: dict[str, bool] = {}
        legs = [leg for leg in self.legs.values() if not leg.final]
        for leg in sorted(legs, key=lambda leg: leg.side == "buy"):
            try:
                self._enforce_leg(leg, limit, now, cache)
            except Exception:
                log.exception("Leg %s %s: stopping account %s failed", leg.uid, leg.label, limit.account_id)

    def _enforce_leg(self, leg: Leg, limit: AccountLimit, now: int, cache: dict[str, bool]) -> None:
        if leg.state == WT:
            self._stop_waiting(leg, limit)
            return
        account = leg.account(limit.account_id)
        if account is None:
            return
        if not account.held and not account.busy:
            if leg.state in OPEN_STATES and not account.entered:
                account.error = account.error or f"{self._halted_text(limit)}."
                self._check_entry_failure(leg)
            return
        for order in account.entries():
            self._stop_entry(leg, account, order)
        if self._limit_tried(account) or account.hand_exit == limit.halt["ref"]:
            return
        for order in account.exits():
            if order.cancel == "unfilled" and not order.final:
                order.cancel = "timeout"
                account.market_exit = True
        if self._limit_holds(leg, account, now):
            if account.limit_wait == "hedge":
                self._hedge_kept(leg, account, limit, now)
            return
        self._limit_exit(leg, account, limit, now)

    def _stop_waiting(self, leg: Leg, limit: AccountLimit) -> None:
        who = f"Account {limit.account_id} was stopped by its {self._halt_name(limit)}"
        listed = leg.execution.get("accounts") or []
        if limit.account_id not in {item["account_id"] for item in listed}:
            return
        if all(self._halted(item["account_id"]) is not None for item in listed):
            self._exit(leg, reason="manual", remark=f"{who}, and no account is left to enter", lead=who)
            return
        key = f"limitwait:{limit.halt['ref']}"
        if key not in leg.alerts:
            leg.alerts.add(key)
            self._emit(leg, "account", f"{who}: the waiting leg won't enter it while it is stopped.")

    def _stop_entry(self, leg: Leg, account: LegAccount, order: LegOrder) -> None:
        if order.final:
            return
        if order.cancel in ("market", "cut"):
            order.cancel = "kill"
            return
        if not order.cancel:
            self.hedge_waits.pop(order.intent_id, None)
            self._cancel(leg, account, order, "kill")

    def _limit_tried(self, account: LegAccount) -> bool:
        """Whether this position's one exit on a stopped account failed, so nothing exits it by itself any more."""
        limit = self._halted(account.account_id)
        return limit is not None and account.exit_failed and account.limit_failed == limit.halt["ref"]

    def _closed_by_limit(self, account: LegAccount) -> bool:
        limit = self._halted(account.account_id)
        return limit is not None and account.limit_exit == limit.halt["ref"] != account.hand_exit

    def _by_hand(self, account: LegAccount) -> None:
        """The user's own exit on a stopped account goes out at once, whatever the limit still waits for."""
        limit = self._halted(account.account_id)
        account.hand_exit = None if limit is None else limit.halt["ref"]

    @staticmethod
    def _uncertain(order: LegOrder) -> bool:
        return order.final and (order.error or {}).get("kind") == ENGINE_RESTARTED

    def _limit_holds(self, leg: Leg, account: LegAccount, now: int) -> bool:
        """Every automatic exit on a stopped account passes here, whoever asked for it: the limit, a strategy or a
        level. Answers whether it must not go out now."""
        limit = self._halted(account.account_id)
        account.limit_wait = None
        if limit is None or account.hand_exit == limit.halt["ref"]:
            return False
        doubt = next((o for o in account.orders if o.kind in EXIT_SIDE and self._uncertain(o)), None)
        if doubt is not None and account.held:
            account.exit_failed = True
            self._limit_exit_failed(leg, account, doubt)
            return True
        account.limit_wait = self._limit_wait(leg, account, limit, now)
        return account.limit_wait is not None

    def _limit_wait(self, leg: Leg, account: LegAccount, limit: AccountLimit, now: int) -> str | None:
        if not self._limit_open(leg.instrument, now, {}):
            return "market"
        if leg.side == "buy" and self._sold_against(leg, limit.account_id):
            return "hedge"
        cancelling = any(o.cancel and not o.final for o in (*account.entries(), *account.exits()))
        if cancelling and now - (ms_of(limit.halt["at"]) or 0) < LIMIT_CANCEL_WAIT_MS:
            return "cancel"
        return None

    @staticmethod
    def _hedged_by(leg: Leg) -> str | None:
        cash = leg.instrument.split(":")[0] in CASH_SEGMENTS
        return leg.underlying or (leg.instrument if cash else None)

    def _sold_against(self, leg: Leg, account_id: int) -> list[Leg]:
        """The account's sold legs that this bought one may hedge and that aren't closed yet."""
        found = []
        base, segment = self._hedged_by(leg), leg.instrument.split(":")[0]
        for other in self.legs.values():
            account = other.account(account_id) if other.side == "sell" else None
            if account is None or not (account.held or account.busy):
                continue
            theirs = self._hedged_by(other)
            related = base == theirs if base and theirs else segment == other.instrument.split(":")[0]
            if related:
                found.append(other)
        return found

    def _hedge_kept(self, leg: Leg, account: LegAccount, limit: AccountLimit, now: int) -> None:
        if not account.held:
            return
        sold = self._sold_against(leg, account.account_id)
        failed = any(a.exit_failed for other in sold if (a := other.account(account.account_id)) is not None)
        if not failed and now - (ms_of(limit.halt["at"]) or now) < LIMIT_HEDGE_WARN_MS:
            return
        names = ", ".join(sorted({other.label for other in sold}))
        self._alert(
            leg,
            "critical",
            f"limithedge:{account.account_id}:{limit.halt['ref']}",
            f"{self._who(account)}: {leg.label} is still open after the {self._halt_name(limit)}",
            f"{plural(account.held, leg.unit)} of {leg.label} ({leg.symbol or leg.instrument}) may hedge the sold "
            f"{names}, which isn't closed yet, so selling it now could leave that position unprotected. Close {names}, "
            f"or mark it flat from Positions if it is already closed at the broker; {leg.label} then exits by itself. "
            "You can also exit it from Positions now.",
            account.account_id,
        )

    def _limit_exit(self, leg: Leg, account: LegAccount, limit: AccountLimit, now: int) -> None:
        lead = f"{self._who(account)} was stopped by its {self._halt_name(limit)}"
        account.market_exit = True
        for order in account.exits():
            if order.final:
                continue
            if order.scheduled:
                order.send_at_ms = now
            elif order.order_type == "LIMIT" and order.protection is None:
                self._cancel(leg, account, order, "timeout")
        failed = account.exit_failed
        account.exit_failed = False
        if leg.state in OPEN_STATES and not account.closed_out:
            account.limit_exit = limit.halt["ref"]
            self._account_exit(leg, account, lead)
            return
        if failed:
            account.error = None
            account.exit_tries = 0
        sent = self._reconcile(leg, account)
        if sent:
            self._emit(leg, "account", f"{lead}; sent an exit for {plural(sent, leg.unit)} still held.")
        if sent or failed:
            self._check_attention(leg)

    def _limit_exit_failed(self, leg: Leg, account: LegAccount, order: LegOrder) -> None:
        limit = self._halted(account.account_id)
        if limit is None or not account.held:
            return
        account.limit_failed = limit.halt["ref"]
        account.hand_exit = None
        account.limit_wait = None
        account.closed_out = True
        for waiting in account.exits():
            if waiting.scheduled:
                self._drop(waiting, "CANCELLED", "Not sent: this position's exit already failed once.", "dropped")
        for stop in account.live_stops():
            self._cancel(leg, account, stop, "exit")
        account.error = account.error or order.reason or "The exit may already have reached the broker."
        held = f"{plural(account.held, leg.unit)} of {leg.label} ({leg.symbol or leg.instrument})"
        why = (order.reason or "the order failed").rstrip(".")
        if self._uncertain(order):
            what = (
                f"An exit for {held} may already have reached the broker, so Volrix doesn't send another. Check the "
                "position at the broker first."
            )
        else:
            what = f"The exit for {held} failed: {why}. It is sent only once, so the position is still open."
        self._alert(
            leg,
            "critical",
            f"limitexit:{order.intent_id}",
            f"{self._who(account)}: {leg.label} wasn't closed by the {self._halt_name(limit)}",
            f"{what} Its stop-loss, target and strategy no longer exit it. Close it at the broker and mark it flat "
            "from Positions, or exit it from Positions.",
            account.account_id,
        )

    def _limit_busy(self, limit: AccountLimit) -> tuple[bool, bool]:
        held = busy = False
        for leg in self.legs.values():
            account = leg.account(limit.account_id)
            if account is not None:
                held = held or account.held > 0
                busy = busy or account.busy
        return held, busy

    def _not_closed(self, limit: AccountLimit) -> list[str]:
        """Positions whose one exit was used and that nothing closes any more."""
        return sorted(
            {
                leg.label
                for leg in self.legs.values()
                if (account := leg.account(limit.account_id)) is not None
                and account.held
                and not account.busy
                and self._limit_tried(account)
            }
        )

    def _still_closing(self, limit: AccountLimit) -> bool:
        return limit.halt is not None and any(
            account.busy or (account.held > 0 and not self._limit_tried(account))
            for leg in self.legs.values()
            if (account := leg.account(limit.account_id)) is not None
        )

    def _end_halt(self, limit: AccountLimit, now: int) -> None:
        day = self._today(now)
        if day <= limit.halt["day"] or any(self._limit_busy(limit)):
            return
        counted = {name: self._limit_pnl(limit, now, name) for name in COUNT_FROM}
        if any(pnl is None for pnl in counted.values()):
            return
        limit.reset_uids = [leg.uid for leg in self.legs.values() if leg.account(limit.account_id) is not None]
        self._clear_halt(limit)
        self._add_offsets(limit, day, {name: -(pnl or 0.0) for name, pnl in counted.items()})

    def _clear_halt(self, limit: AccountLimit) -> None:
        halt, limit.halt = limit.halt, None
        limit.breach = None
        self._save_limit(limit)
        self._limit_event(limit, "cleared", halt)

    def _limit_status(self, limit: AccountLimit, now: int) -> dict[str, Any]:
        counted = {name: self._limit_pnl(limit, now, name) for name in COUNT_FROM}
        pnl = counted[limit.count_from]
        return {
            "account_id": limit.account_id,
            "max_loss": limit.max_loss,
            "max_profit": limit.max_profit,
            "currency": limit.currency,
            "count_from": limit.count_from,
            "moved_day": limit.moved_day,
            "moved_stop": limit.moved_stop,
            "moved_target": limit.moved_target,
            "pnl": None if pnl is None else round(pnl, 2),
            "counted": {name: None if value is None else round(value, 2) for name, value in counted.items()},
            "estimated": self._estimated(now, limit.account_id),
            "halt": None if limit.halt is None else dict(limit.halt),
            "closing": self._still_closing(limit),
            "not_closed": self._not_closed(limit),
        }

    def _op_limits_sync(self, request: dict[str, Any]) -> dict[str, Any]:
        listed = request.get("accounts")
        if not isinstance(listed, list):
            raise LegError("Give the accounts with limits.")
        self._configure_limits(listed)
        now = self.clock()
        self._roll_closes(now)
        self._note_marks(now)
        return {
            "ok": True,
            "accounts": [self._limit_status(limit, now) for limit in self.limits.values()],
            "closes_wanted": self._closes_wanted(now),
            "day": self.closes_day,
        }

    def _op_limits_status(self, request: dict[str, Any]) -> dict[str, Any]:
        account_id = whole(request.get("account_id"), "account_id")
        limit = self.limits.get(account_id)
        if limit is None:
            limit = AccountLimit(account_id)
            limit.configure(self._limit_fields(request))
        now = self.clock()
        self._roll_closes(now)
        self._note_marks(now)
        return {
            "ok": True,
            "account": self._limit_status(limit, now),
            "closes_wanted": self._closes_wanted(now),
            "day": self.closes_day,
        }

    def _op_limits_set(self, request: dict[str, Any]) -> dict[str, Any]:
        account_id = whole(request.get("account_id"), "account_id")
        now = self.clock()
        self._note_marks(now)
        limit = self.limits.get(account_id) or AccountLimit(account_id)
        wanted = AccountLimit.from_snapshot(limit.snapshot())
        wanted.configure(self._limit_fields(request))
        day = self._today(now)
        stop, target = wanted.level(MAX_LOSS, day)[0], wanted.level(MAX_PROFIT, day)[0]
        if stop is not None and target is not None and stop >= target:
            raise LegError(
                f"The stop, {self._limit_money(wanted, stop)}, has to be below the target, "
                f"{self._limit_money(wanted, target)}. Nothing was changed."
            )
        if limit.halt is None and wanted.active(day):
            pnl = self._limit_pnl(wanted, now)
            kind = None if pnl is None else wanted.breached(pnl, day)
            if kind is not None:
                raise LegError(
                    f"The P&L counted is {self._limit_money(wanted, pnl)}, already past a "
                    f"{self._limit_text(wanted, kind, day)}. Saving it would close this account at once, so "
                    "nothing was changed. Use the kill switch to close it now, or choose another amount."
                )
        self.limits[account_id] = limit
        limit.configure(self._limit_fields(request))
        limit.breach = None
        self._save_limit(limit)
        return {"ok": True, "account": self._limit_status(limit, now)}

    @staticmethod
    def _limit_fields(request: dict[str, Any]) -> dict[str, Any]:
        return {name: request.get(name) for name in LIMIT_FIELDS}

    def _op_limits_resume(self, request: dict[str, Any]) -> dict[str, Any]:
        account_id = whole(request.get("account_id"), "account_id")
        limit = self._halted(account_id)
        if limit is None:
            raise LegError("This account isn't stopped by a limit.")
        now = self.clock()
        self._note_marks(now)
        if self._limit_busy(limit)[1]:
            raise LegError("This account is still being closed. Resume it once its orders are done.")
        if any(
            account.held and not self._limit_tried(account) and (leg.state == DONE or account.closed_out)
            for leg in self.legs.values()
            if (account := leg.account(account_id)) is not None
        ):
            raise LegError("This account is still being closed. Resume it once its orders are done.")
        left = self._not_closed(limit)
        if left:
            raise LegError(
                f"{', '.join(left)} couldn't be closed and is still open here, with nothing watching it. Exit it or "
                "mark it flat from Positions first, then resume."
            )
        pnl = self._limit_pnl(limit, now)
        day = self._today(now)
        if pnl is None and limit.active(day):
            raise LegError("The P&L isn't known yet, because a price is missing. Try again in a moment.")
        kind = None if pnl is None else limit.breached(pnl, day)
        if kind is not None:
            name = limit_name(kind, limit.level(kind, day)[1])
            raise LegError(
                f"The P&L counted is {self._limit_money(limit, pnl)}, still past the {name}. Move, raise or "
                "remove the limit first, then resume."
            )
        self._clear_halt(limit)
        return {"ok": True, "account": self._limit_status(limit, now)}
