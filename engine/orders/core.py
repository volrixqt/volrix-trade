from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from brokers.network.route import Route
from brokers.shared.base import IST
from brokers.shared.capabilities import CAPABILITIES, Capabilities
from brokers.shared.orders import OrderAdapter
from core.trading import protection

from ..book.book import BookService, InstrumentSource
from ..models.access import CredentialSource
from ..models.account import Account
from ..models.orders import Parent, utcnow
from .accounts import AccountsMixin
from .admission import AdmissionMixin
from .alerts import AlertsMixin
from .cancels import CancelsMixin
from .chase import ChaseMixin
from .constants import (
    ALERT_COOLDOWN,
    EARLY_CANCEL_TTL,
    FAST_POLLS,
    INTENT_TTL,
    LEVERAGE_TTL,
    MODIFY_TTL,
    POLL_INTERVAL,
    UNCERTAIN_TIMEOUT,
    WARM_EVERY,
)
from .events import EventsMixin
from .fill_delays import FillDelaysMixin
from .leverage import LeverageMixin
from .modifies import ModifiesMixin
from .polling import PollingMixin
from .ratelimit import Clock
from .reconcile import ReconcileMixin
from .recovery import RecoveryMixin
from .sending import SendingMixin
from .trades import TradesMixin
from .unconfirmed import UnconfirmedMixin
from .warm import WarmMixin

log = logging.getLogger("volrix.engine")

Publish = Callable[[int, dict[str, Any], str | None], None]
Alert = Callable[[dict[str, Any]], None]
Routed = Callable[[str, Route], OrderAdapter | None]
Touch = Callable[[str, str], Awaitable[Decimal | None]]


def today_ist() -> date:
    return utcnow().astimezone(IST).date()


class Engine(
    AccountsMixin,
    AlertsMixin,
    EventsMixin,
    AdmissionMixin,
    SendingMixin,
    LeverageMixin,
    ChaseMixin,
    PollingMixin,
    FillDelaysMixin,
    TradesMixin,
    ReconcileMixin,
    UnconfirmedMixin,
    CancelsMixin,
    ModifiesMixin,
    WarmMixin,
    RecoveryMixin,
):
    def __init__(
        self,
        *,
        adapters: dict[str, OrderAdapter],
        credentials: CredentialSource,
        publish: Publish,
        master: Callable[[], InstrumentSource | None],
        clock: Clock | None = None,
        headroom: float = 0.85,
        poll_interval: float = POLL_INTERVAL,
        uncertain_timeout: float = UNCERTAIN_TIMEOUT,
        intent_ttl: float = INTENT_TTL,
        modify_ttl: float = MODIFY_TTL,
        today: Callable[[], date] = today_ist,
        capabilities: dict[str, Capabilities] | None = None,
        alert: Alert | None = None,
        alert_cooldown: float = ALERT_COOLDOWN,
        routed: Routed | None = None,
        leverage_ttl: float = LEVERAGE_TTL,
        fast_polls: tuple[float, ...] = FAST_POLLS,
        warm_every: float = WARM_EVERY,
        touch: Touch | None = None,
        chase_every: float = protection.CHASE_EVERY,
    ):
        self.adapters = adapters
        self.touch = touch
        self.chase_every = chase_every
        self.fast_polls = fast_polls
        self.warm_every = warm_every
        self.warm_ids: set[int] = set()
        self.leverage_ttl = leverage_ttl
        self.routed = routed
        self.routed_adapters: dict[tuple[str, Route], OrderAdapter] = {}
        self.capabilities = capabilities or CAPABILITIES
        self.credentials = credentials
        self.publish = publish
        self.master = master
        self.clock = clock or Clock()
        self.headroom = headroom
        self.poll_interval = poll_interval
        self.uncertain_timeout = uncertain_timeout
        self.intent_ttl = intent_ttl
        self.modify_ttl = modify_ttl
        self.today = today
        self.parents: dict[str, Parent] = {}
        self.accounts: dict[int, Account] = {}
        self.known_intents: set[str] = set()
        self.known_modifies: set[str] = set()
        self.admitting: dict[str, dict[str, Any]] = {}
        self.early_cancels: dict[str, float] = {}
        self.tasks: set[asyncio.Task] = set()
        self.commands: dict[str, asyncio.Task] = {}
        self.retiring: set[asyncio.Task] = set()
        self.alert = alert
        self.alert_cooldown = alert_cooldown
        self.alerted: dict[str, float] = {}
        self.book = BookService(self)

    def _spawn(self, coro: Awaitable, name: str) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        task.set_name(name)
        self.tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def in_order(self, intent_id: str, make: Callable[[], Awaitable], name: str) -> asyncio.Task:
        before = self.commands.get(intent_id)

        async def run() -> None:
            if before is not None and not before.done():
                await asyncio.wait({before})
            await make()

        task = self._spawn(run(), name)
        self.commands[intent_id] = task

        def done(finished: asyncio.Task) -> None:
            if self.commands.get(intent_id) is finished:
                del self.commands[intent_id]

        task.add_done_callback(done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("Engine task %s failed", task.get_name(), exc_info=task.exception())

    async def close(self) -> None:
        for task in list(self.tasks | self.retiring):
            task.cancel()
        await asyncio.gather(*self.tasks, *self.retiring, return_exceptions=True)

    async def idle(self) -> None:
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    def forget_old(self, keep: timedelta = timedelta(days=1)) -> None:
        if self.early_cancels:
            now = self.clock.now()
            for intent_id, at in list(self.early_cancels.items()):
                if now - at > EARLY_CANCEL_TTL:
                    del self.early_cancels[intent_id]
        cutoff = utcnow() - keep
        for intent_id, parent in list(self.parents.items()):
            if parent.final and parent.updated_at < cutoff:
                del self.parents[intent_id]
