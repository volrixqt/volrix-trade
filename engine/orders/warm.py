from __future__ import annotations

import asyncio
import logging

from brokers.shared.capabilities import ORDER_BOOK

from ..models.access import Access, AccountUnavailable
from ..models.account import Account
from .constants import WARM_CHECK, WARM_SHARE

log = logging.getLogger("volrix.engine")


class WarmMixin:
    def warmable(self, account: Account) -> bool:
        return all(
            w.seconds / self.warm_every <= WARM_SHARE * w.limit for w in account.limits[ORDER_BOOK].windows
        )

    async def warm(self, account_id: int) -> bool:
        started = self.clock.now()
        try:
            access = await self.credentials.get(account_id)
        except AccountUnavailable:
            self.warm_ids.discard(account_id)
            return False
        if access.broker == "paper" or access.broker not in self.adapters:
            self.warm_ids.discard(account_id)
            return False
        account = self.account(account_id, access.broker)
        if not self.warmable(account):
            return True
        account.used_at = self.clock.now()
        state = await self.book.refresh(account_id)
        if state in ("logged_out", "expired"):
            self.warm_ids.discard(account_id)
            account.warmed = False
            return False
        if state == "ok":
            await self._warm_orders(account, access)
        if state == "ok" and not account.warmed:
            account.warmed = True
            log.info(
                "Warmed up %s account %s for orders in %.3f s; kept warm every %.0f s",
                self.capabilities[account.broker].name,
                account_id,
                self.clock.now() - started,
                self.warm_every,
            )
        return state == "ok"

    async def _warm_orders(self, account: Account, access: Access) -> None:
        warm = getattr(self.adapter(account, access), "warm", None)
        if warm is None:
            return
        try:
            await warm(access.credentials, access.session)
        except Exception as exc:
            log.info("Warming the order host of account %s failed (%s)", account.id, type(exc).__name__)

    def active_accounts(self) -> list[int]:
        found = {parent.request.account_id for parent in self.parents.values() if not parent.final}
        for intent_id in self.known_intents:
            parts = intent_id.split(".")
            if len(parts) == 4 and parts[0] == "lg" and parts[3].isdigit():
                found.add(int(parts[3]))
        return sorted(found)

    def warm_soon(self, account_id: int) -> None:
        self.warm_ids.add(account_id)
        self._spawn(self.warm(account_id), f"warm {account_id}")

    async def _warm_quietly(self, account_id: int) -> None:
        try:
            await self.warm(account_id)
        except Exception:
            log.exception("Warming up account %s failed", account_id)

    async def warm_due(self) -> None:
        now = self.clock.now()
        due = []
        for account_id in sorted(self.warm_ids):
            account = self.accounts.get(account_id)
            if account is None or account.used_at is None or now - account.used_at >= self.warm_every:
                due.append(self._warm_quietly(account_id))
        await asyncio.gather(*due)

    async def keep_warm(self) -> None:
        while True:
            await self.clock.sleep(WARM_CHECK)
            await self.warm_due()
