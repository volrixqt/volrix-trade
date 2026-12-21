from __future__ import annotations

import logging

from brokers.shared.capabilities import ORDER_BOOK

from ..models.account import Account
from ..models.orders import utcnow
from .constants import FAST_WINDOW_MAX, WAIT_LOG_EVERY
from .ratelimit import Limiter

log = logging.getLogger("volrix.engine")


class FillDelaysMixin:
    def _window(self, limiter: Limiter, index: int | None) -> str:
        if index is None:
            return "order-book"
        window = limiter.limits[index]
        names = {1.0: "second", 60.0: "minute", 3600.0: "hour", 86400.0: "day"}
        name = names.get(window.seconds)
        if name is None:
            name = f"{window.seconds / 60:g} minutes" if window.seconds % 60 == 0 else f"{window.seconds:g} s"
        return f"{window.limit}/{name}"

    @staticmethod
    def _duration(seconds: float) -> str:
        if seconds < 90:
            return f"{max(seconds, 1):.0f} s"
        if seconds < 5400:
            return f"{seconds / 60:.0f} min"
        return f"{seconds / 3600:.1f} h"

    def _pending_text(self, account: Account, limit: int = 5) -> str:
        children = list(account.tracked.values())
        shown = ", ".join(
            f"{c.intent_id} (broker id {c.broker_order_id})" if c.broker_order_id else c.intent_id
            for c in children[:limit]
        )
        more = len(children) - limit
        return shown + (f" and {more} more" if more > 0 else "")

    def _fills_delayed(self, account: Account, wait: float) -> None:
        limiter = account.limits[ORDER_BOOK]
        now = self.clock.now()
        used_up = limiter.wait_time(now) > 0
        index = limiter.binding(now) if used_up else limiter.pace(now, FAST_WINDOW_MAX).window
        limit = self._window(limiter, index)
        state = "is used up" if used_up else "is nearly used up, so reads are spaced out"
        name = self.capabilities[account.broker].name
        pending = self._pending_text(account)
        if account.delay_logged_at is None or now - account.delay_logged_at >= WAIT_LOG_EVERY - 1e-6:
            account.delay_logged_at = now
            log.warning(
                "Account %s: next %s order-book read in %.1f s (limit %s %s); %d order(s) pending: %s",
                account.id,
                name,
                wait,
                limit,
                "used up" if used_up else "nearly used up",
                len(account.tracked),
                pending,
            )
        if account.delayed is not None:
            return
        account.delayed = f"{account.id}:{int(utcnow().timestamp())}"
        self._alert(
            account.id,
            "warning",
            "fills_delayed",
            f"Fills from {name} are delayed",
            f"Fills from {name} are delayed: its order-book limit ({limit}) {state}; the next read is in "
            f"about {self._duration(wait)}. Pending: {pending}.",
            key=f"engine:fills_delayed:{account.delayed}",
            cooldown=0,
            category="orders",
        )

    def _fills_flowing(self, account: Account) -> None:
        if account.delayed is None:
            return
        episode, account.delayed = account.delayed, None
        account.delay_logged_at = None
        name = self.capabilities[account.broker].name
        if account.tracked:
            message = f"Reads of {name}'s order book are back to normal; fills are seen again as they happen."
        else:
            message = f"No orders are pending at {name} any more; the delayed fills have all been seen."
        log.info("Account %s: %s", account.id, message)
        self._alert(
            account.id,
            "info",
            "fills_flowing",
            f"Fills from {name} are back to normal",
            message,
            key=f"engine:fills_flowing:{episode}",
            cooldown=0,
            category="orders",
        )
