from __future__ import annotations

import logging

from brokers.shared.base import BrokerError, RateLimited, SessionExpired
from brokers.shared.capabilities import ORDER_BOOK, ORDERS, TRADE_BOOK
from brokers.shared.orders import NotAtExchange
from core.trading.orders import is_final

from ..models.access import AccountUnavailable
from ..models.account import Account
from ..models.orders import Child, Parent, utcnow
from .constants import (
    BLIND_CANCELS,
    CANCEL_ATTEMPTS,
    EARLY_CANCEL_TTL,
    FAST_WINDOW_MAX,
    LEG_INTENT_PREFIX,
    RATE_LIMIT_BACKOFF,
    REFRESH_WAIT,
)
from .ratelimit import CANCEL

log = logging.getLogger("volrix.engine")


class CancelsMixin:
    async def _refresh(self, account: Account, parent: Parent, child: Child) -> bool:
        if child.seen_at is not None and child.refused_at is not None and child.seen_at > child.refused_at:
            return True
        limits = account.limits
        roomy = not self.tight(limits[ORDER_BOOK].pace(self.clock.now(), FAST_WINDOW_MAX))
        if roomy and await self._read_by_id(account, parent, child):
            return True
        if roomy and child.broker_order_id and await limits.acquire_read(ORDER_BOOK, within=REFRESH_WAIT):
            book = await self._call(account, "order_book", ORDER_BOOK)
            if book is not None:
                self.reconcile(account, book)
                if any(row.broker_order_id == child.broker_order_id for row in book):
                    log.info(
                        "Account %s: read the order book after a refused cancel: order %s is %s",
                        account.id,
                        child.broker_order_id,
                        child.broker_status or child.status,
                    )
                    return True
        if (
            not account.needs_trade_book
            and hasattr(account.adapter, "trade_book")
            and await limits.acquire_read(TRADE_BOOK, within=REFRESH_WAIT)
        ):
            account.trades_read_at = self.clock.now()
            trades = await self._call(account, "trade_book", TRADE_BOOK)
            if trades is not None:
                self.fills_from_trades(account, trades)
                if is_final(child.status):
                    return True
        return False

    async def _read_by_id(self, account: Account, parent: Parent, child: Child) -> bool:
        child.looked_up_at = None
        look_up = getattr(account.adapter, "orders_by_id", None)
        if look_up is None or not child.broker_order_id:
            return False
        if not await account.limits.acquire_read(ORDER_BOOK, within=REFRESH_WAIT):
            return False
        now = self.clock.now()
        child.looked_up_at = now
        try:
            access = await self.credentials.get(account.id)
            rows = await self.adapter(account, access).orders_by_id(
                access.credentials, access.session, [child.broker_order_id]
            )
        except (BrokerError, AccountUnavailable) as exc:
            log.warning(
                "Reading order %s of account %s by id failed (%s)", child.broker_order_id, account.id, exc
            )
            child.looked_up_at = None
            return False
        row = next((r for r in rows if r.broker_order_id == child.broker_order_id), None)
        if row is None:
            child.looked_up_at = None
            return False
        log.info(
            "Account %s: read order %s by id after a refused cancel: %s",
            account.id,
            row.broker_order_id,
            row.broker_status or row.status,
        )
        self._apply_row(account, parent, child, row, now)
        if is_final(child.status):
            account.tracked.pop(child.client_id, None)
        return True

    async def cancel(self, intent_id: str, signed_at: float | None = None) -> bool:
        parent = self.parents.get(intent_id)
        if parent is None and intent_id in self.admitting:
            self.admitting[intent_id]["cancel"] = True
            return True
        if parent is None and intent_id and intent_id not in self.known_intents:
            age = None if signed_at is None else utcnow().timestamp() - signed_at
            if age is not None and age > EARLY_CANCEL_TTL:
                log.info(
                    "Cancel of %s was sent %d s ago and the engine has no such order; not holding it",
                    intent_id[:64],
                    int(age),
                )
                return False
            self.early_cancels[intent_id] = self.clock.now()
            log.info("Cancel of %s arrived before its order; holding it for %.0f s", intent_id[:64], EARLY_CANCEL_TTL)
            return True
        if parent is None or parent.final:
            return False
        parent.cancel_requested = True
        self._update_parent(parent)
        for child in parent.children:
            if not is_final(child.status):
                self._spawn(self._cancel_child(parent, child), f"cancel {child.client_id}")
        return True

    def cancel_open(self, account_id: int, signed_at: float | None = None) -> list[str]:
        found = [
            intent_id
            for intent_id, parent in self.parents.items()
            if parent.request.account_id == account_id
            and not parent.final
            and not parent.cancel_requested
            and not intent_id.startswith(LEG_INTENT_PREFIX)
        ]
        for intent_id in found:
            self.in_order(
                intent_id,
                lambda intent_id=intent_id: self.cancel(intent_id, signed_at),
                f"cancel {intent_id[:64]}",
            )
        taking = []
        for intent_id, held in self.admitting.items():
            if str(held["account_id"]) == str(account_id) and not intent_id.startswith(LEG_INTENT_PREFIX):
                held["cancel"] = True
                taking.append(intent_id)
        log.info(
            "Account %s: cancelling %d open order(s) not owned by the leg handler and %d still being taken",
            account_id,
            len(found),
            len(taking),
        )
        return found + taking

    async def _cancel_child(self, parent: Parent, child: Child) -> None:
        account = self.accounts.get(child.account_id)
        if account is None or child.cancelling:
            return
        child.cancelling = True
        try:
            await self._cancel_attempts(account, parent, child)
        finally:
            child.cancelling = False
            if not is_final(child.status) and child.client_id not in account.tracked:
                account.tracked[child.client_id] = child
                self._wake(account)

    async def _cancel_attempts(self, account: Account, parent: Parent, child: Child) -> None:
        tries = 0
        if not getattr(account.adapter, "cancels_by_client_id", False):
            for _ in range(CANCEL_ATTEMPTS):
                if child.broker_order_id is not None or is_final(child.status):
                    break
                await self.clock.sleep(1.0)
            if child.broker_order_id is None and not is_final(child.status):
                name = self.capabilities[account.broker].name
                self.note(
                    parent,
                    f"{name} hasn't confirmed child {child.seq} yet, so there is nothing to cancel; the cancel "
                    "goes out if the order appears in its order book.",
                    child=child,
                )
                return
        for _ in range(CANCEL_ATTEMPTS):
            if is_final(child.status):
                return
            if child.refused_at is not None:
                if await self._refresh(account, parent, child):
                    child.blind_cancels = 0
                    child.refused_at = None
                    if is_final(child.status):
                        return
                elif child.blind_cancels >= BLIND_CANCELS:
                    self._cancel_blind(account, parent, child)
                    return
                else:
                    child.blind_cancels += 1
                if tries:
                    await self.clock.sleep(1.0)
                    if is_final(child.status):
                        return
            try:
                access = await self.credentials.get(account.id)
            except AccountUnavailable as exc:
                self.note(parent, f"Couldn't cancel child {child.seq}: {exc}", child=child)
                return

            def delayed(wait: float, ahead: int, seq: int = child.seq) -> None:
                self.note(
                    parent,
                    f"Waiting for {self.capabilities[account.broker].name}'s rate limit before cancelling child {seq} "
                    f"(about {wait:.2f} s; {ahead} call(s) ahead).",
                    kind="rate_limit",
                )

            await account.limits.acquire(ORDERS, CANCEL, delayed)
            try:
                await self.adapter(account, access).cancel(
                    access.credentials,
                    access.session,
                    child.spec,
                    child.broker_order_id,
                    child.exchange_order_id,
                )
            except NotAtExchange:
                await self.clock.sleep(1.0)
                continue
            except RateLimited as exc:
                log.error("LIMITER BUG: %s answered 429 to a cancel (%s)", account.broker, exc.message)
                self._rate_limited(account, "a cancel", exc)
                account.limits.backoff(ORDERS, RATE_LIMIT_BACKOFF)
                continue
            except SessionExpired as exc:
                self.credentials.invalidate(account.id)
                self.note(parent, f"Couldn't cancel child {child.seq}: {exc.message}", child=child)
                self._read_failed(account, "cancel", exc)
                return
            except BrokerError as exc:
                self.route_failed(account, access, exc)
                child.cancel_refusals += 1
                child.refused_at = self.clock.now()
                log.info(
                    "%s child %s: %s refused the cancel of order %s (%s); reading its state before retrying",
                    parent.intent_id,
                    child.seq,
                    self.capabilities[account.broker].name,
                    child.broker_order_id,
                    exc.message,
                )
                tries += 1
                if tries >= 3:
                    if await self._refresh(account, parent, child):
                        child.refused_at = None
                        child.blind_cancels = 0
                        if is_final(child.status):
                            return
                    self.note(parent, f"Couldn't cancel child {child.seq}: {exc.message}", child=child)
                    return
                continue
            child.cancel_refusals = 0
            child.refused_at = None
            child.blind_cancels = 0
            self._track(account, child)
            return
        self.note(parent, f"Gave up cancelling child {child.seq}; cancel it at the broker.", child=child)

    def _cancel_blind(self, account: Account, parent: Parent, child: Child) -> None:
        if child.blind_cancels > BLIND_CANCELS:
            return
        child.blind_cancels += 1
        name = self.capabilities[account.broker].name
        message = (
            f"{name} refused {BLIND_CANCELS} cancels of order {parent.intent_id} (broker id "
            f"{child.broker_order_id}, child {child.seq}) and its state can't be read now. The engine stops "
            "cancelling it until a read shows it still open: check it at the broker."
        )
        log.warning("Account %s: %s", account.id, message)
        self.note(
            parent, message, child=child, kind="cancel", status="UNCONFIRMED", ref=f"cancel:{child.client_id}"
        )
        self._alert(
            account.id,
            "warning",
            "cancel_unconfirmed",
            f"Can't confirm the cancel of {parent.intent_id}",
            message,
            key=f"engine:cancel_unconfirmed:{child.client_id}",
            category="orders",
        )
