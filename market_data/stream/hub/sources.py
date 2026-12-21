from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from brokers.shared.capabilities import STREAMS
from core.marketdata.plan import PlanAccount, PlannedInstrument

from ..connectors.base import (
    AccessProvider,
    Connector,
    ConnectorHealth,
    ConnectorOptions,
    HubInput,
    Subscription,
)

log = logging.getLogger("volrix.stream.sources")


@dataclass
class Placement:
    placed: list[str] = field(default_factory=list)
    no_token: list[str] = field(default_factory=list)
    no_room: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)

    @property
    def missing(self) -> list[str]:
        return self.no_token + self.no_room + self.unsupported

    def reasons(self) -> str:
        parts = []
        if self.no_token:
            parts.append(f"{len(self.no_token)} not listed at the broker")
        if self.no_room:
            parts.append(f"{len(self.no_room)} without room")
        if self.unsupported:
            parts.append(f"{len(self.unsupported)} on an account without a stream connector")
        return ", ".join(parts)


@dataclass
class AccountSlot:
    account: PlanAccount
    connectors: list[Connector]
    max_connections: int
    created: int = 0


class SourcePool:
    def __init__(
        self,
        factories: dict[str, Callable[..., Connector]],
        access: AccessProvider,
        sink: HubInput,
        options: ConnectorOptions,
    ) -> None:
        self.factories = factories
        self.access = access
        self.sink = sink
        self.options = options
        self.accounts: dict[int, AccountSlot] = {}
        self.placed: dict[tuple[int, str], Connector] = {}
        self.named: dict[str, Connector] = {}

    def set_accounts(self, accounts: dict[int, PlanAccount]) -> None:
        for account_id, account in accounts.items():
            if account_id not in self.accounts:
                limits = STREAMS.get(account.broker)
                self.accounts[account_id] = AccountSlot(account, [], limits.connections if limits else 1)
            else:
                slot = self.accounts[account_id]
                if slot.account.broker != account.broker:
                    limits = STREAMS.get(account.broker)
                    slot.max_connections = limits.connections if limits else 1
                slot.account = account

    def supports(self, account_id: int) -> bool:
        slot = self.accounts.get(account_id)
        return slot is not None and slot.account.broker in self.factories

    def broker(self, account_id: int) -> str | None:
        slot = self.accounts.get(account_id)
        return slot.account.broker if slot else None

    def subscription(self, account_id: int, item: PlannedInstrument) -> Subscription | None:
        broker = self.broker(account_id)
        token = item.tokens.get(broker) if broker else None
        if token is None:
            return None
        return Subscription(item.key, token.token, token.exchange, token.symbol, token.lot_size)

    def connector_of(self, account_id: int, key: str) -> Connector | None:
        return self.placed.get((account_id, key))

    def connectors(self) -> list[Connector]:
        return [c for slot in self.accounts.values() for c in slot.connectors]

    async def assign(self, account_id: int, items: list[PlannedInstrument]) -> Placement:
        result = Placement()
        slot = self.accounts.get(account_id)
        if slot is None or slot.account.broker not in self.factories:
            result.unsupported = [i.key for i in items]
            return result
        pending = []
        obsolete = []
        for item in items:
            subscription = self.subscription(account_id, item)
            current = self.connector_of(account_id, item.key)
            if (
                current is not None
                and subscription is not None
                and current.subscriptions.get(item.key) == subscription
            ):
                result.placed.append(item.key)
                continue
            if current is not None:
                obsolete.append(item.key)
            if subscription is None:
                result.no_token.append(item.key)
            else:
                pending.append(subscription)
        if obsolete:
            await self.release(account_id, obsolete)
        start = 0
        failed: set[int] = set()
        while start < len(pending):
            connector = next((c for c in slot.connectors if c.room > 0 and id(c) not in failed), None)
            if connector is None:
                if len(slot.connectors) >= slot.max_connections:
                    result.no_room.extend(s.key for s in pending[start:])
                    break
                factory = self.factories[slot.account.broker]
                slot.created += 1
                connector = factory(account_id, slot.created, self.access, self.sink, self.options)
                slot.connectors.append(connector)
                self.named[connector.name] = connector
                await connector.start()
            take = pending[start : start + connector.room]
            if not take:
                result.no_room.extend(s.key for s in pending[start:])
                break
            start += len(take)
            try:
                await connector.subscribe(take)
            except Exception:
                log.exception("%s: subscription failed", connector.name)
                failed.add(id(connector))
            for subscription in take:
                if connector.subscriptions.get(subscription.key) == subscription:
                    self.placed[(account_id, subscription.key)] = connector
                    result.placed.append(subscription.key)
                else:
                    result.no_room.append(subscription.key)
        return result

    async def release(self, account_id: int, keys: list[str]) -> None:
        slot = self.accounts.get(account_id)
        if slot is None:
            return
        by_connector: dict[int, tuple[Connector, list[str]]] = {}
        for key in keys:
            connector = self.placed.pop((account_id, key), None)
            if connector is not None:
                by_connector.setdefault(id(connector), (connector, []))[1].append(key)
        for connector, gone in by_connector.values():
            try:
                await connector.unsubscribe(gone)
            except Exception:
                log.exception("%s: unsubscribe failed", connector.name)
            if not connector.subscriptions:
                slot.connectors.remove(connector)
                self.named.pop(connector.name, None)
                await connector.stop()

    async def halt(self) -> None:
        for slot in self.accounts.values():
            for connector in slot.connectors:
                await connector.stop()

    def clear(self) -> None:
        for slot in self.accounts.values():
            slot.connectors.clear()
        self.placed.clear()
        self.named.clear()

    async def stop(self) -> None:
        await self.halt()
        self.clear()

    def health(self) -> list[ConnectorHealth]:
        return [c.health() for c in self.connectors()]
