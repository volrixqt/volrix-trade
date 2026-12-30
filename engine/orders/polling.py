from __future__ import annotations

import logging
from collections.abc import Callable

from brokers.shared.base import BrokerError, BrokerUnreachable, RateLimited, SessionExpired
from brokers.shared.capabilities import ORDER_BOOK, TRADE_BOOK
from brokers.shared.orders import BrokerOrder
from core.trading.orders import is_final

from ..models.access import Access, AccountUnavailable
from ..models.account import Account
from ..models.orders import Child
from .constants import (
    FAST_WINDOW_MAX,
    FILLS_DELAYED,
    FILLS_FLOWING,
    LOOKUP_EVERY,
    LOOKUP_MAX,
    RATE_LIMIT_BACKOFF,
    READ_RETRY_MAX,
    REFRESH_WAIT,
    UNCONFIRMED_POLL,
    UNREACHABLE_ALERT_AFTER,
    WAIT_LOG_EVERY,
)
from .ratelimit import Pace

log = logging.getLogger("volrix.engine")


def unanswered(exc: Exception) -> bool:
    if isinstance(exc, (SessionExpired, RateLimited)) or not isinstance(exc, BrokerError):
        return False
    return isinstance(exc, BrokerUnreachable) or exc.status >= 500


class PollingMixin:
    def _track(self, account: Account, child: Child) -> None:
        account.tracked[child.client_id] = child
        child.sent_at = self.clock.now()
        self._wake(account)

    def _wake(self, account: Account) -> None:
        if account.poller is None or account.poller.done():
            account.poller = self._spawn(self._poll(account), f"poll {account.broker}#{account.id}")
        else:
            account.wake.set()

    def fast_gap(self, account: Account) -> float:
        windows = [w for w in account.limits[ORDER_BOOK].windows if w.seconds <= FAST_WINDOW_MAX]
        return max((w.seconds / w.limit for w in windows), default=0.0)

    def unconfirmed_only(self, account: Account) -> bool:
        return (
            bool(account.tracked)
            and not account.trades_due
            and all(child.unconfirmed_day is not None for child in account.tracked.values())
        )

    def next_read(self, account: Account, started: float | None) -> float:
        now = self.clock.now()
        due = now if started is None else started + self.poll_interval
        if not account.tracked:
            return due
        limiter = account.limits[ORDER_BOOK]
        if started is not None and self.unconfirmed_only(account):
            return max(started + max(self.poll_interval, UNCONFIRMED_POLL), now + limiter.wait_time(now))
        pace = limiter.pace(now, FAST_WINDOW_MAX, since=limiter.last)
        if pace.gap and limiter.last is not None:
            due = max(due, limiter.last + pace.gap)
        if started is not None and not self.tight(pace):
            gap = started + self.fast_gap(account)
            for child in account.tracked.values():
                if child.sent_at is None:
                    continue
                for offset in self.fast_polls:
                    at = child.sent_at + offset
                    if at > started:
                        due = min(due, max(at, gap))
                        break
        return max(due, now + limiter.wait_time(now))

    def tight(self, pace: Pace) -> bool:
        return pace.full and pace.gap > self.poll_interval

    def _retry_in(self, account: Account) -> float:
        return min(self.poll_interval * 2 ** min(account.failures, 10), READ_RETRY_MAX)

    async def _poll(self, account: Account) -> None:
        started: float | None = None
        try:
            while await self._turn(account, started):
                started = self.clock.now()
                try:
                    if account.tracked:
                        book = await self._read(account, "order_book")
                        if book is None:
                            continue
                        book = book + await self._look_up_missing(account, book)
                        self.reconcile(account, book)
                    if account.trades_due:
                        trades = await self._read(account, "trade_book")
                        self.record_trades(account, trades)
                except Exception:
                    account.failures += 1
                    log.exception(
                        "Account %s: reading or applying the %s order book failed; trying again",
                        account.id,
                        self.capabilities[account.broker].name,
                    )
                    await self.clock.sleep(self._retry_in(account))
        finally:
            self._fills_flowing(account)

    async def _turn(self, account: Account, started: float | None) -> bool:
        first = True
        while account.tracked or account.trades_due:
            wait = self.next_read(account, started) - self.clock.now()
            if account.tracked and first and wait <= FILLS_FLOWING:
                self._fills_flowing(account)
            first = False
            if wait <= 0:
                return True
            nap = min(wait, WAIT_LOG_EVERY)
            if (
                account.tracked
                and wait > 2 * max(self.poll_interval, self.fast_gap(account))
                and not self.unconfirmed_only(account)
            ):
                due = self._trades_due_in(account)
                if due is not None and due <= 0:
                    await self._trade_book_fills(account)
                    continue
                if due is not None:
                    nap = min(nap, due)
            if account.tracked and wait > FILLS_DELAYED:
                self._fills_delayed(account, wait)
                if account.delay_logged_at is not None:
                    nap = min(nap, max(account.delay_logged_at + WAIT_LOG_EVERY - self.clock.now(), 0.01))
            account.wake.clear()
            await self.clock.wait(account.wake, nap)
        return False

    def _read_waiting(self, account: Account, what: str) -> Callable[[float, float], None]:
        def waiting(wait: float, waited: float) -> None:
            log.warning(
                "Account %s: the %s read has waited %.0f s for %s's rate limit, about %.0f s to go; "
                "%d order(s) pending",
                account.id,
                what.replace("_", " "),
                waited,
                self.capabilities[account.broker].name,
                wait,
                len(account.tracked),
            )

        return waiting

    async def _read(self, account: Account, what: str) -> list | None:
        category = ORDER_BOOK if what == "order_book" else TRADE_BOOK
        if not await account.limits.acquire_read(category, waiting=self._read_waiting(account, what)):
            await self.clock.sleep(self.poll_interval)
            return None
        return await self._call(account, what, category)

    async def _call(self, account: Account, what: str, category: str) -> list | None:
        access: Access | None = None
        account.used_at = self.clock.now()
        try:
            access = await self.credentials.get(account.id)
            rows = await getattr(self.adapter(account, access), what)(access.credentials, access.session)
        except RateLimited as exc:
            log.error("LIMITER BUG: %s answered 429 to a %s read (%s)", account.broker, what, exc.message)
            self._rate_limited(account, f"a {what.replace('_', ' ')} read", exc)
            account.limits.backoff(category, RATE_LIMIT_BACKOFF * 2)
            return None
        except (BrokerError, AccountUnavailable) as exc:
            if isinstance(exc, SessionExpired):
                self.credentials.invalidate(account.id)
            if access is not None:
                self.route_failed(account, access, exc)
            account.failures += 1
            log.warning("%s of account %s failed (%s)", what.replace("_", " ").capitalize(), account.id, exc)
            self._read_failed(account, what, exc)
            if what == "order_book" and unanswered(exc):
                await self._read_tracked_by_id(account)
            await self.clock.sleep(self._retry_in(account))
            return None
        account.failures = 0
        if what == "order_book":
            self.book.remember(account.id, account.broker, "orders", rows)
        self._route_ok(access)
        return rows

    async def _read_tracked_by_id(self, account: Account) -> None:
        rows = await self._look_up_missing(account, [], "the order book didn't answer")
        if not rows:
            return
        by_id = {row.broker_order_id: row for row in rows}
        now = self.clock.now()
        for child in list(account.tracked.values()):
            parent = self.parents.get(child.intent_id)
            row = by_id.get(child.broker_order_id or "")
            if parent is None or row is None:
                continue
            self._apply_row(account, parent, child, row, now)
            if is_final(child.status):
                account.tracked.pop(child.client_id, None)

    async def _look_up_missing(
        self, account: Account, book: list[BrokerOrder], why: str = "missing from the order book"
    ) -> list[BrokerOrder]:
        look_up = getattr(account.adapter, "orders_by_id", None)
        if look_up is None:
            return []
        now = self.clock.now()
        seen = {row.broker_order_id for row in book}
        missing = [
            child
            for child in account.tracked.values()
            if child.broker_order_id
            and child.broker_order_id not in seen
            and (child.looked_up_at is None or now - child.looked_up_at >= LOOKUP_EVERY)
        ][: getattr(account.adapter, "by_id_max", LOOKUP_MAX)]
        if not missing or self.tight(account.limits[ORDER_BOOK].pace(now, FAST_WINDOW_MAX)):
            return []
        if not await account.limits.acquire_read(ORDER_BOOK, within=REFRESH_WAIT):
            return []
        for child in missing:
            child.looked_up_at = now
        try:
            access = await self.credentials.get(account.id)
            rows = await self.adapter(account, access).orders_by_id(
                access.credentials, access.session, [child.broker_order_id for child in missing]
            )
        except (BrokerError, AccountUnavailable) as exc:
            log.warning(
                "Looking up %d order(s) of account %s by id failed (%s)", len(missing), account.id, exc
            )
            return []
        returned = {row.broker_order_id for row in rows}
        for child in missing:
            if child.broker_order_id not in returned and not child.lookup_missed:
                child.lookup_missed = True
                log.warning(
                    "Account %s: order %s of %s is missing from the order book and reading it by id found nothing",
                    account.id,
                    child.broker_order_id,
                    child.intent_id,
                )
        found = [row for row in rows if row.broker_order_id not in seen]
        if found:
            log.info(
                "Account %s: %d order(s) %s, read by id: %s",
                account.id,
                len(found),
                why,
                ", ".join(f"{row.broker_order_id} {row.status}" for row in found),
            )
        return found

    def _read_failed(self, account: Account, what: str, exc: Exception) -> None:
        pending = len(account.tracked)
        if not pending:
            return
        name = self.capabilities[account.broker].name
        orders = f"{pending} order{'s' if pending != 1 else ''}"
        reason = exc.message if isinstance(exc, BrokerError) else str(exc)
        if isinstance(exc, (SessionExpired, AccountUnavailable)):
            self._alert(
                account.id,
                "critical",
                "session",
                f"{name} session lost with orders pending",
                f"{reason} The engine can't track {orders} still open at the broker. Log in again now.",
            )
        elif unanswered(exc) and account.failures >= UNREACHABLE_ALERT_AFTER:
            self._alert(
                account.id,
                "critical",
                "unreachable",
                f"{name} unreachable with orders pending",
                f"The {what.replace('_', ' ')} failed {account.failures} times in a row ({reason}). "
                f"{orders.capitalize()} still open at the broker can't be tracked until it answers.",
            )
