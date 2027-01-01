from __future__ import annotations

import asyncio
import logging

from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy

from core.messaging.messaging import (
    ASSIGNMENT_CHANGED,
    CALENDAR_UPDATED,
    LEGS_PRICES,
    LEGS_RPC,
    LEGS_STATUS,
    ORDER_EVENTS_STREAM,
    SETTINGS_UPDATED,
)
from core.security.assignment import LegsGuard

from ..config.nats import CONSUMER
from ..database.recovery import StateRecoveryMixin
from ..database.state import StatefulPublish, StateStore, state_key
from ..manager.core import LegManager
from .clock import ClockMixin
from .handlers import HandlersMixin
from .publisher import Publisher
from .requests import RequestsMixin

log = logging.getLogger("volrix.legs")


class LegService(HandlersMixin, RequestsMixin, ClockMixin, StateRecoveryMixin):
    def __init__(self, nc, js, redis, publisher: Publisher) -> None:
        self.nc = nc
        self.js = js
        self.redis = redis
        self.publisher = publisher
        self.state = StateStore(publisher)
        self.manager = LegManager(
            publish=StatefulPublish(publisher, self.state), on_forget=self.state.drop, on_limit=self.state.save
        )
        self.manager.calendar_ready = False
        self.subscription = None
        self.waiters: list[asyncio.Future] = []
        self.idle = False
        self.checking: asyncio.Future | None = None
        self.handling: set[asyncio.Task] = set()
        self.rpc_chain: dict[str, asyncio.Future] = {}
        self.dropped = 0
        self.recovered_from = ""
        self.held: dict[str, str] = {}
        self.calendar_loaded = False
        self.position_check_loaded = False
        self.position_wake = asyncio.Event()
        self.guard: LegsGuard | None = None
        self.gc_holds = 0
        self.gc_was_enabled = True

    async def start(self, stop: asyncio.Event) -> bool:
        while not stop.is_set():
            try:
                self.subscription = await self.js.pull_subscribe(
                    "orders.event.>",
                    durable=CONSUMER,
                    stream=ORDER_EVENTS_STREAM,
                    config=ConsumerConfig(
                        ack_policy=AckPolicy.EXPLICIT,
                        deliver_policy=DeliverPolicy.NEW,
                        ack_wait=60,
                        max_deliver=-1,
                    ),
                )
                break
            except Exception:
                log.warning("Couldn't open the order events consumer; retrying", exc_info=True)
                await asyncio.sleep(3)
        if self.subscription is None:
            return False
        snapshot = await self.recover(stop)
        if snapshot is None:
            return False
        self.manager.unmanaged.update(self.held)
        self.manager.restore_limits(snapshot.get("limit_states") or [], snapshot.get("limits"))
        restored = self.manager.restore(snapshot.get("legs") or [], snapshot.get("orders") or {})
        for leg in list(self.manager.legs.values()):
            self.state.save(self.manager.snapshot(leg))
        log.info(
            "Restored %d leg(s) with %d order state(s) from %s",
            restored,
            len(snapshot.get("orders") or {}),
            self.recovered_from,
        )
        state_key()
        await self.seed_marks()
        limits = {"pending_msgs_limit": 200_000, "pending_bytes_limit": 512 * 1024 * 1024}
        await self.nc.subscribe("md.tick.>", cb=self.on_ticks, **limits)
        await self.nc.subscribe("md.bar.>", cb=self.on_bars, **limits)
        await self.nc.subscribe(LEGS_RPC, cb=self.on_rpc)
        await self.nc.subscribe(LEGS_STATUS, cb=self.on_status)
        await self.nc.subscribe(LEGS_PRICES, cb=self.on_prices)
        await self.nc.subscribe(CALENDAR_UPDATED, cb=self.on_calendar)
        await self.nc.subscribe(SETTINGS_UPDATED, cb=self.on_settings)
        if self.guard is not None:
            await self.nc.subscribe(ASSIGNMENT_CHANGED, cb=self.guard.on_changed)
        return True
