from __future__ import annotations

import asyncio
import itertools
import logging
import time
import uuid
from collections.abc import Iterable, Mapping

from fastapi import FastAPI

from core.marketdata.codec import TICK, TS, CodecError, tick_body
from core.marketdata.ticks import SEGMENT_CODES, SEGMENT_NAMES, split_key
from core.messaging.messaging import MD_WATCH

from ...nats.ticker import watch_instruments
from .atm import Quote

log = logging.getLogger("volrix.ticker")

LIMITS = {"pending_msgs_limit": 50_000, "pending_bytes_limit": 128 * 1024 * 1024}
RENEW_SECONDS = 5.0
RETRY_SECONDS = 2.0


class TickHub:
    def __init__(self, app: FastAPI):
        self.app = app
        self.id = f"backend-{uuid.uuid4().hex[:12]}"
        self.last: dict[str, Quote] = {}
        self.watchers: dict[int, frozenset[str]] = {}
        self.wanted: frozenset[str] = frozenset()
        self.tokens: dict[int, frozenset[int]] = {}
        self.subscription = None
        self.subscribed_on = None
        self.registered: frozenset[str] | None = None
        self.renew_at = 0.0
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()
        self.ticks = 0

    @property
    def nc(self):
        messaging = getattr(self.app.state, "messaging", None)
        return messaging.nc if messaging is not None and messaging.connected else None

    @property
    def connected(self) -> bool:
        return self.nc is not None

    async def watch(self, keys: Iterable[str]) -> int:
        watcher = next(self.ids)
        async with self.lock:
            self.watchers[watcher] = frozenset(keys)
            await self._sync()
        return watcher

    async def change(self, watcher: int, keys: Iterable[str]) -> None:
        async with self.lock:
            if watcher in self.watchers:
                self.watchers[watcher] = frozenset(keys)
                await self._sync()

    async def unwatch(self, watcher: int) -> None:
        async with self.lock:
            self.watchers.pop(watcher, None)
            await self._sync()

    async def keep(self) -> None:
        nc = self.nc
        if nc is None or (self.subscribed_on is nc and time.monotonic() < self.renew_at):
            return
        async with self.lock:
            await self._sync()

    def prime(self, quotes: Mapping[str, Quote]) -> None:
        for key, quote in quotes.items():
            if key not in self.wanted:
                continue
            held = self.last.get(key)
            if held is None or held.ts < quote.ts:
                self.last[key] = quote

    async def _sync(self) -> None:
        wanted = frozenset().union(*self.watchers.values())
        tokens: dict[int, set[int]] = {}
        for key in wanted:
            try:
                segment, token = split_key(key)
            except ValueError:
                continue
            tokens.setdefault(SEGMENT_CODES[segment], set()).add(token)
        self.wanted = wanted
        self.tokens = {code: frozenset(found) for code, found in tokens.items()}
        for key in [k for k in self.last if k not in wanted]:
            del self.last[key]
        if not wanted:
            await self._release()
            return
        nc = self.nc
        if nc is None:
            return
        if self.subscription is None or self.subscribed_on is not nc:
            self.subscription = await nc.subscribe(MD_WATCH, cb=self.on_ticks, **LIMITS)
            self.subscribed_on = nc
            self.registered = None
        if wanted != self.registered or time.monotonic() >= self.renew_at:
            await self._register(wanted)

    async def _register(self, keys: frozenset[str]) -> None:
        done = await watch_instruments(self.app, self.id, sorted(keys))
        if not done:
            log.debug("The stream didn't take the watched instruments; asking again in %.0f s", RETRY_SECONDS)
        self.registered = keys if done else None
        self.renew_at = time.monotonic() + (RENEW_SECONDS if done else RETRY_SECONDS)

    async def _release(self) -> None:
        subscription, self.subscription, self.subscribed_on = self.subscription, None, None
        if subscription is not None:
            try:
                await subscription.unsubscribe()
            except Exception as exc:
                log.debug("Couldn't unsubscribe from the watched ticks (%s)", type(exc).__name__)
        if self.registered and self.connected:
            await self._register(frozenset())
        self.registered = None

    async def on_ticks(self, message) -> None:
        try:
            body = tick_body(message.data)
        except CodecError:
            return
        tokens = self.tokens
        last = self.last
        for record in TICK.iter_unpack(body):
            wanted = tokens.get(record[1])
            if wanted is None or record[4] not in wanted:
                continue
            ts = record[5] if record[0] & TS else record[7]
            key = f"{SEGMENT_NAMES[record[1]]}:{record[4]}"
            held = last.get(key)
            if held is not None and held.ts > ts:
                continue
            last[key] = Quote(record[8] / 100, ts)
            self.ticks += 1


def hub_of(app: FastAPI) -> TickHub:
    hub = getattr(app.state, "ticker", None)
    if hub is None:
        hub = app.state.ticker = TickHub(app)
    return hub
