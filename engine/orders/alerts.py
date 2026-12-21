from __future__ import annotations

import logging

from brokers.shared.base import BrokerError

from ..models.account import Account
from ..models.orders import iso, utcnow

log = logging.getLogger("volrix.engine")


class AlertsMixin:
    def _alert(
        self,
        account_id: int,
        level: str,
        kind: str,
        title: str,
        message: str,
        *,
        key: str | None = None,
        cooldown: float | None = None,
        category: str = "system",
    ) -> None:
        if self.alert is None:
            return
        key = key or f"engine:{account_id}:{kind}"
        cooldown = self.alert_cooldown if cooldown is None else cooldown
        now = self.clock.now()
        last = self.alerted.get(key)
        if last is not None and now - last < cooldown:
            return
        self.alerted[key] = now
        try:
            self.alert(
                {
                    "level": level,
                    "category": category,
                    "title": title,
                    "message": message,
                    "account_id": account_id,
                    "dedupe_key": key,
                    "cooldown": cooldown,
                    "at": iso(utcnow()),
                }
            )
        except Exception:
            log.exception("Couldn't queue an alert")

    def _rate_limited(self, account: Account, what: str, exc: BrokerError) -> None:
        name = self.capabilities[account.broker].name
        self._alert(
            account.id,
            "warning",
            "rate_limited",
            f"{name} rate-limited the engine",
            f"{name} answered 429 to {what} ({exc.message}). The engine's limiter should prevent this; "
            "it backed off and carried on.",
        )
