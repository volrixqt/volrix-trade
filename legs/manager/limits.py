from __future__ import annotations

import logging
from typing import Any

from core.messaging.messaging import LEG_EVENT
from core.trading.orders import ENGINE_RESTARTED

from ..config.manager import LIMIT_CONFIRM_MS, LIMIT_EXIT_RETRIES, LIMIT_EXIT_RETRY_MS
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.limit import CLOSES_UID, COUNT_FROM, ENTRY, MAX_LOSS, MAX_PROFIT, AccountLimit, limit_name
from ..models.states import CURRENCY_SIGNS, EXIT_SIDE, OPEN_STATES, WT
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

    def _drop_halted(self, leg: Leg) -> None:
        listed = leg.execution.get("accounts") or []
        halted = [limit for item in listed if (limit := self._halted(item["account_id"])) is not None]
        if not halted:
            return
        if len(halted) == len(listed):
            raise LegError(f"{'; '.join(self._halted_text(limit) for limit in halted)}.")
        stopped = {limit.account_id for limit in halted}
        leg.execution["accounts"] = [item for item in listed if item["account_id"] not in stopped]

    def _limit_money(self, limit: AccountLimit, value: float) -> str:
        return f"{'-' if value < 0 else ''}{CURRENCY_SIGNS[limit.currency]}{abs(value):,.2f}"

    def _today(self, now: int) -> str:
        return self._ist_day(now).isoformat()

    def _mark(self, key: str) -> float | None:
        price = self.last(key)
        return price if price is not None else self.marks.get(key)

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
        left = left or ms_of(leg.exit_at) or leg.updated_ms
        return bool(left) and self._today(left) == day

    def _leg_account_pnl(self, leg: Leg, account: LegAccount) -> float | None:
        entry = account.entry_avg if account.entry_avg is not None else leg.entry_price
        if entry is None:
            return 0.0
        total = 0.0
        exited = account.exited
        if exited:
            out = account.exit_avg if account.exit_avg is not None else leg.exit_price
            if out is not None:
                total += (out - entry) * exited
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

    def _watch_limit(self, limit: AccountLimit, now: int) -> None:
        day = self._today(now)
        if not limit.active(day):
            return
        pnl = self._limit_pnl(limit, now)
        kind = None if pnl is None else limit.breached(pnl, day)
        if kind is None:
            limit.breach = None
            return
        if limit.breach != kind:
            limit.breach = kind
            limit.breach_since_ms = now
            return
        if now - limit.breach_since_ms < LIMIT_CONFIRM_MS:
            return
        cache: dict[str, bool] = {}
        held = {
            leg.instrument.split(":")[0]
            for leg in self.legs.values()
            if (account := leg.account(limit.account_id)) is not None and account.held
        }
        if held and not any(self._market_open(segment, now, cache) for segment in held):
            return
        self._halt_account(limit, kind, pnl, now)

    def _halt_account(self, limit: AccountLimit, kind: str, pnl: float, now: int) -> None:
        day = self._today(now)
        level, moved = limit.level(kind, day)
        limit.breach = None
        limit.exit_retries = {}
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
        account_id = limit.account_id
        reason = f"stopped by its {self._halt_name(limit)}"
        if leg.state == WT:
            self._account_off(leg, account_id, False, reason)
            return
        account = leg.account(account_id)
        if account is None:
            return
        if not account.held and not account.busy:
            if leg.state in OPEN_STATES and not account.entered:
                account.error = account.error or f"{self._halted_text(limit)}."
                self._check_entry_failure(leg)
            return
        if not self._market_open(leg.instrument.split(":")[0], now, cache):
            for order in account.entries():
                self._stop_entry(leg, account, order)
            return
        account.market_exit = True
        if leg.state in OPEN_STATES and not account.closed_out:
            account.exit_failed = False
            self._account_off(leg, account_id, True, reason)
        for order in account.entries():
            self._stop_entry(leg, account, order)
        for order in account.exits():
            if order.final:
                continue
            if order.scheduled:
                order.send_at_ms = now
            elif order.cancel == "unfilled":
                order.cancel = "timeout"
            elif order.order_type == "LIMIT" and order.protection is None:
                self._cancel(leg, account, order, "timeout")
        if account.exit_failed:
            self._retry_limit_exit(leg, account, limit, now)
        elif self._exit_missing(leg, account) > 0:
            self._reconcile(leg, account)

    def _stop_entry(self, leg: Leg, account: LegAccount, order: Any) -> None:
        if order.final:
            return
        if order.cancel in ("market", "cut"):
            order.cancel = "kill"
            return
        if not order.cancel:
            self.hedge_waits.pop(order.intent_id, None)
            self._cancel(leg, account, order, "kill")

    def _retry_limit_exit(self, leg: Leg, account: LegAccount, limit: AccountLimit, now: int) -> None:
        if not account.held or any(not o.final for o in account.orders):
            return
        last = next((o for o in reversed(account.orders) if o.kind in EXIT_SIDE), None)
        if last is not None and (last.error or {}).get("kind") == ENGINE_RESTARTED:
            return
        tried, due = limit.exit_retries.get(leg.uid, (0, 0))
        if tried >= LIMIT_EXIT_RETRIES:
            return
        if not due:
            limit.exit_retries[leg.uid] = (tried, now + LIMIT_EXIT_RETRY_MS * (tried + 1))
            return
        if now < due:
            return
        limit.exit_retries[leg.uid] = (tried + 1, 0)
        account.exit_failed = False
        account.exit_tries = 0
        sent = self._reconcile(leg, account)
        self._emit(
            leg,
            "account",
            f"{self._who(account)}: the exit failed while the account is being closed; sent it again for "
            f"{plural(sent, leg.unit)} (try {tried + 1} of {LIMIT_EXIT_RETRIES}).",
        )
        self._check_attention(leg)

    def _limit_busy(self, limit: AccountLimit) -> tuple[bool, bool]:
        held = busy = False
        for leg in self.legs.values():
            account = leg.account(limit.account_id)
            if account is not None:
                held = held or account.held > 0
                busy = busy or account.busy
        return held, busy

    def _end_halt(self, limit: AccountLimit, now: int) -> None:
        day = self._today(now)
        if day <= limit.halt["day"] or any(self._limit_busy(limit)):
            return
        counted = {name: self._limit_pnl(limit, now, name) for name in COUNT_FROM}
        if counted[limit.count_from] is None:
            return
        self._clear_halt(limit)
        self._add_offsets(limit, day, {name: -(pnl or 0.0) for name, pnl in counted.items()})

    def _clear_halt(self, limit: AccountLimit) -> None:
        halt, limit.halt = limit.halt, None
        limit.breach = None
        limit.exit_retries = {}
        self._save_limit(limit)
        self._limit_event(limit, "cleared", halt)

    def _limit_status(self, limit: AccountLimit, now: int) -> dict[str, Any]:
        counted = {name: self._limit_pnl(limit, now, name) for name in COUNT_FROM}
        pnl = counted[limit.count_from]
        held, busy = self._limit_busy(limit)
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
            "closing": limit.halt is not None and (held or busy),
        }

    def _op_limits_sync(self, request: dict[str, Any]) -> dict[str, Any]:
        listed = request.get("accounts")
        if not isinstance(listed, list):
            raise LegError("Give the accounts with limits.")
        self._configure_limits(listed)
        now = self.clock()
        self._roll_closes(now)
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
        return {
            "ok": True,
            "account": self._limit_status(limit, now),
            "closes_wanted": self._closes_wanted(now),
            "day": self.closes_day,
        }

    def _op_limits_set(self, request: dict[str, Any]) -> dict[str, Any]:
        account_id = whole(request.get("account_id"), "account_id")
        now = self.clock()
        limit = self.limits.get(account_id) or AccountLimit(account_id)
        wanted = AccountLimit.from_snapshot({**limit.snapshot(), **self._limit_fields(request)})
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
        if self._limit_busy(limit)[1]:
            raise LegError("This account is still being closed. Resume it once its orders are done.")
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
