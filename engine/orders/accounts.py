from __future__ import annotations

import asyncio
import logging

from brokers.network.route import Route
from brokers.shared.base import RouteError
from brokers.shared.orders import OrderAdapter

from ..models.access import Access
from ..models.account import Account
from .constants import RETIRE_AFTER, ROUTE_ALERT_COOLDOWN, ROUTED_ADAPTERS
from .ratelimit import RateBudget

log = logging.getLogger("volrix.engine")


class AccountsMixin:
    def account(self, account_id: int, broker: str) -> Account:
        account = self.accounts.get(account_id)
        if account is None or account.broker != broker:
            caps = self.capabilities[broker]
            account = Account(
                id=account_id,
                broker=broker,
                adapter=self.adapters[broker],
                limits=RateBudget(
                    f"{broker}#{account_id}", caps.rate_limits, headroom=self.headroom, clock=self.clock
                ),
                needs_trade_book=not caps.order_book_has_fills,
            )
            self.accounts[account_id] = account
        if broker != "paper":
            self.warm_ids.add(account_id)
        return account

    def adapter(self, account: Account, access: Access) -> OrderAdapter:
        if access.route is None or self.routed is None:
            return account.adapter
        route = access.route
        key = (account.broker, route)
        adapter = self.routed_adapters.pop(key, None)
        if adapter is None:
            for stale in [k for k in self.routed_adapters if k[0] == account.broker and k[1].id == route.id]:
                self._retire(self.routed_adapters.pop(stale))
            while len(self.routed_adapters) >= ROUTED_ADAPTERS:
                self._retire(self.routed_adapters.pop(next(iter(self.routed_adapters))))
            adapter = self.routed(account.broker, route) or account.adapter
        self.routed_adapters[key] = adapter
        return adapter

    def _retire(self, adapter: OrderAdapter) -> None:
        if any(adapter is shared for shared in self.adapters.values()):
            return
        task = asyncio.ensure_future(self._close_later(adapter))
        task.set_name("close a routed adapter")
        self.retiring.add(task)
        task.add_done_callback(self.retiring.discard)

    async def _close_later(self, adapter: OrderAdapter) -> None:
        await self.clock.sleep(RETIRE_AFTER)
        try:
            await adapter.aclose()
        except Exception:
            log.warning("Closing a routed adapter's connections failed", exc_info=True)

    @staticmethod
    def route_key(route: Route) -> str:
        return f"static-ip:{route.id}:failing"

    def route_failed(self, account: Account, access: Access, exc: BaseException) -> None:
        if not isinstance(exc, RouteError) or access.route is None:
            return
        name = self.capabilities[account.broker].name
        self._alert(
            account.id,
            "error",
            "route",
            f"Static IP “{access.route.label}” isn't working",
            f"{exc.message} The engine can't reach {name} through it for this account: orders are "
            "rejected, never sent another way, until it works again. Check it on the Brokers page.",
            key=self.route_key(access.route),
            cooldown=ROUTE_ALERT_COOLDOWN,
            category="network",
        )

    def _route_ok(self, access: Access) -> None:
        if access.route is not None:
            self.alerted.pop(self.route_key(access.route), None)
