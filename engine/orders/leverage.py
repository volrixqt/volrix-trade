from __future__ import annotations

import asyncio
from decimal import Decimal

from brokers.shared.base import BrokerError, RateLimited, SessionExpired, failure
from brokers.shared.capabilities import ORDERS, OTHER
from brokers.shared.orders import OrderSpec
from core.trading import leverage as leverage_rules

from ..models.access import Access
from ..models.account import Account
from ..models.orders import Parent
from .constants import RATE_LIMIT_BACKOFF, REJECTED
from .ratelimit import PLACE


class LeverageMixin:
    def _leverage_lock(self, parent: Parent, account: Account, access: Access) -> asyncio.Lock | None:
        if not leverage_rules.applies(account.broker, parent.series) or parent.template is None:
            return None
        if not hasattr(self.adapter(account, access), "set_leverage"):
            return None
        return account.leverage_locks.setdefault(parent.template.token, asyncio.Lock())

    def forget_leverage(self, account_id: int | None = None) -> None:
        for account in self.accounts.values():
            if account_id is None or account.id == account_id:
                account.leverage.clear()

    def _leverage_note(self, parent: Parent, message: str, status: str) -> None:
        self.note(parent, message, kind="leverage", status=status, ref=f"lev:{parent.intent_id}:{status}")

    async def _current_leverage(
        self, account: Account, access: Access, spec: OrderSpec
    ) -> tuple[Decimal | None, str | None]:
        cached = account.leverage.get(spec.token)
        if cached is not None and self.clock.now() - cached[1] < self.leverage_ttl:
            return cached[0], None
        await account.limits.acquire(OTHER)
        try:
            found = await self.adapter(account, access).leverage(access.credentials, access.session, spec)
        except SessionExpired as exc:
            self.credentials.invalidate(account.id)
            return None, exc.message
        except BrokerError as exc:
            self.route_failed(account, access, exc)
            return None, exc.message
        account.leverage[spec.token] = (found.value, self.clock.now())
        return found.value, None

    async def _apply_leverage(
        self, parent: Parent, account: Account, access: Access, spec: OrderSpec
    ) -> bool:
        symbol = parent.broker_symbol or spec.symbol
        asked = parent.request.leverage
        setting = leverage_rules.account_value(access.settings, symbol)
        want = leverage_rules.wanted(asked, setting)
        show = leverage_rules.text
        current, problem = await self._current_leverage(account, access, spec)
        if want is None:
            parent.leverage = current
            if current is None:
                self._leverage_note(
                    parent,
                    f"Couldn't read {symbol}'s leverage on Delta ({problem}); no leverage is set for this "
                    "account or order, so the order goes out at whatever Delta has.",
                    "UNKNOWN",
                )
            else:
                self._leverage_note(
                    parent,
                    f"Delta has {symbol} at {show(current)}x. No leverage is set for this account or order, so "
                    "Volrix leaves it as it is.",
                    "KEPT",
                )
            return True
        who = "the strategy's link to this account" if parent.request.source == "strategy" else "the order"
        if asked is None:
            why = f"the account's setting for {symbol}"
        elif setting is not None and asked > setting:
            why = f"{who} sets {show(asked)}x, capped at the account's {show(setting)}x"
        elif setting is not None:
            why = f"set by {who}; the account allows up to {show(setting)}x"
        else:
            why = f"set by {who}"
        if current == want:
            parent.leverage = want
            self._leverage_note(
                parent, f"{show(want)}x ({why}); Delta already has {symbol} at {show(want)}x.", "CONFIRMED"
            )
            return True

        def delayed(wait: float, ahead: int) -> None:
            self.note(
                parent,
                f"Waiting for {self.capabilities[account.broker].name}'s rate limit before changing {symbol}'s "
                f"leverage (about {wait:.2f} s; {ahead} call(s) ahead).",
                kind="rate_limit",
            )

        await account.limits.acquire(ORDERS, PLACE, delayed)
        if parent.cancel_requested:
            return False
        account.leverage.pop(spec.token, None)
        before = f"from {show(current)}x " if current is not None else ""
        error = failure(REJECTED)
        try:
            result = await self.adapter(account, access).set_leverage(
                access.credentials, access.session, spec, want
            )
        except RateLimited as exc:
            self._rate_limited(account, "a leverage change", exc)
            account.limits.backoff(ORDERS, RATE_LIMIT_BACKOFF)
            reason, error = f"the broker's rate limit was hit ({exc.message})", exc.to_error()
        except SessionExpired as exc:
            self.credentials.invalidate(account.id)
            reason, error = exc.message, exc.to_error()
        except BrokerError as exc:
            self.route_failed(account, access, exc)
            reason, error = exc.message, exc.to_error()
        else:
            self._route_ok(access)
            account.leverage[spec.token] = (result.value, self.clock.now())
            if result.value == want:
                parent.leverage = want
                self._leverage_note(
                    parent, f"Set {symbol}'s leverage on Delta {before}to {show(want)}x ({why}).", "CHANGED"
                )
                return True
            reason = f"Delta answered {show(result.value)}x"
        parent.leverage = None
        parent.stop_reason = (
            f"Not sent: Delta didn't set {symbol}'s leverage {before}to {show(want)}x ({why}): {reason}"
        )
        parent.stop_error = error
        self._leverage_note(parent, parent.stop_reason, "REFUSED")
        return False
