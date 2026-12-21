from __future__ import annotations

import logging

from core.messaging.messaging import (
    ACCOUNTS_UPDATED,
    CALENDAR_UPDATED,
    GREEKS_STATUS,
    HISTORY_BACKFILLED,
    INSTRUMENTS_UPDATED,
    SETTINGS_UPDATED,
    STREAM_CONTROL,
    STREAM_INSTRUMENTS,
    STREAM_STATUS,
    STREAM_WATCH,
    STREAMS_UPDATED,
    decode,
    encode,
)
from core.security import signing
from core.system.process import answer

from ..config.control import DELTA_SOURCES
from ..config.hub import WATCH_TTL

log = logging.getLogger("volrix.stream")


class SubscriptionsMixin:
    async def subscribe(self) -> None:
        async def on_status(message) -> None:
            await message.respond(encode(self.status()))

        async def on_control(message) -> None:
            try:
                reply = await self.control(str(decode(message.data).get("action") or ""))
            except Exception as exc:
                log.exception("Control failed")
                reply = {"ok": False, "error": type(exc).__name__}
            await message.respond(encode(reply))

        async def on_instruments(message) -> None:
            data = decode(message.data)
            try:
                limit = max(1, min(int(data.get("limit") or 30), 200))
            except (TypeError, ValueError):
                limit = 30
            items = self.hub.instruments(str(data.get("q") or ""), limit)
            await message.respond(encode({"ok": True, "running": self.running, "instruments": items}))

        async def on_watch(message) -> None:
            data = decode(message.data)
            owner = str(data.get("id") or "")[:64]
            keys = data.get("keys")
            if not owner or not isinstance(keys, list):
                await message.respond(encode({"ok": False, "error": "Give an id and a list of keys."}))
                return
            count = self.hub.watch_keys(owner, [str(key) for key in keys])
            await message.respond(encode({"ok": True, "watched": count, "ttl": WATCH_TTL}))

        async def on_calendar(_message) -> None:
            await self.fetch_calendar()
            self.wake.set()

        async def on_instruments_updated(message) -> None:
            sources = decode(message.data).get("sources") or []
            if self.running and any(s in DELTA_SOURCES for s in sources):
                self.replan = "Delta Exchange listed or removed contracts"
                self.wake.set()

        async def on_settings(message) -> None:
            if decode(message.data).get("key") in (None, "market_data"):
                await self.fetch_settings()

        async def on_streams(message) -> None:
            if self.running:
                self.changed("strategies or selections changed")
            else:
                self.plan_fetched = self.plan_attempt = None
            self.wake.set()

        async def on_greeks(message) -> None:
            await message.respond(encode(self.greeks.status()))

        async def on_backfilled(_message) -> None:
            try:
                await self.hub.resume_fills(self.backfill.redis)
            except Exception:
                log.exception("Couldn't resume the no-trade minutes after the start")
            try:
                await self.greeks.backfilled()
            except Exception:
                log.exception("Couldn't queue the Greeks recalculation")

        async def on_accounts(message) -> None:
            account_id = decode(message.data).get("account_id")
            self.access.invalidate(int(account_id) if account_id is not None else None)

        await self.nc.subscribe(STREAM_STATUS, cb=on_status)
        await answer(self.nc, "stream", self.figures)
        await self.nc.subscribe(STREAM_CONTROL, cb=signing.require(on_control))
        await self.nc.subscribe(STREAM_INSTRUMENTS, cb=signing.require(on_instruments))
        await self.nc.subscribe(STREAM_WATCH, cb=signing.require(on_watch))
        await self.nc.subscribe(CALENDAR_UPDATED, cb=on_calendar)
        await self.nc.subscribe(SETTINGS_UPDATED, cb=on_settings)
        await self.nc.subscribe(INSTRUMENTS_UPDATED, cb=on_instruments_updated)
        await self.nc.subscribe(ACCOUNTS_UPDATED, cb=on_accounts)
        await self.nc.subscribe(STREAMS_UPDATED, cb=on_streams)
        await self.nc.subscribe(GREEKS_STATUS, cb=on_greeks)
        await self.nc.subscribe(HISTORY_BACKFILLED, cb=on_backfilled)
