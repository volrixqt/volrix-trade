from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from core.messaging.messaging import (
    CALENDAR_SNAPSHOT,
    ENGINE_BOOK,
    LEGS_OPEN,
    POSITION_CHECK_SETTINGS,
    decode,
    encode,
)
from core.scheduling.market_calendar import Calendar
from core.security import signing
from core.trading.position_check import load as load_position_check

from ..config.nats import CALENDAR_RETRY, POSITION_TIMEOUT, SETTINGS_TIMEOUT
from .heartbeat import beat

log = logging.getLogger("volrix.legs")

OPEN_WAIT = 30.0
OPEN_TRY = 5.0
OPEN_LEAST = 0.05


async def _open_legs(nc, stop: asyncio.Event, wait: float | None = None) -> dict[str, Any] | None:
    delay = 1.0
    deadline = None if wait is None else time.monotonic() + wait
    while not stop.is_set():
        left = OPEN_WAIT if deadline is None else min(OPEN_TRY, max(deadline - time.monotonic(), OPEN_LEAST))
        try:
            data = await _all_pages(nc, left)
            if data.get("ok"):
                return data
            log.warning("Backend couldn't list open legs: %s", data.get("error"))
        except Exception as exc:
            log.info("Waiting for the backend to list open legs (%s)", type(exc).__name__)
        beat()
        if deadline is not None and time.monotonic() + delay > deadline:
            return None
        await asyncio.sleep(delay)
        delay = min(delay * 2, 15)
    return None


async def _all_pages(nc, wait: float) -> dict[str, Any]:
    legs: list[dict[str, Any]] = []
    orders: dict[str, Any] = {}
    limits = None
    after = 0
    while True:
        reply = await signing.request(nc, LEGS_OPEN, encode({"after": after}), wait=wait, what="list of open legs")
        data = decode(reply.data)
        if not data.get("ok"):
            return data
        legs.extend(data.get("legs") or [])
        orders.update(data.get("orders") or {})
        if isinstance(data.get("limits"), list):
            limits = data["limits"]
        following = data.get("next")
        if not isinstance(following, int) or following <= after:
            return {"ok": True, "legs": legs, "orders": orders, "limits": limits}
        after = following


class RequestsMixin:
    async def load_calendar(self) -> bool:
        try:
            reply = await signing.request(
                self.nc, CALENDAR_SNAPSHOT, encode({}), wait=SETTINGS_TIMEOUT, what="calendar"
            )
            data = decode(reply.data)
        except Exception as exc:
            log.warning("No market calendar from the backend yet (%s)", type(exc).__name__)
            return False
        if not data.get("ok") or not isinstance(data.get("calendar"), dict):
            log.warning("The backend sent no market calendar: %s", data.get("error"))
            return False
        try:
            self.manager.calendar = Calendar.from_snapshot(data["calendar"])
        except (KeyError, TypeError, ValueError):
            log.warning("Ignored a malformed market calendar")
            return False
        self.calendar_loaded = True
        self.manager.calendar_ready = True
        return True

    async def keep_calendar(self, stop: asyncio.Event) -> None:
        while not stop.is_set() and not self.calendar_loaded:
            if await self.load_calendar():
                break
            try:
                await asyncio.wait_for(stop.wait(), CALENDAR_RETRY)
            except TimeoutError:
                pass

    async def load_position_check(self) -> bool:
        try:
            reply = await signing.request(
                self.nc, POSITION_CHECK_SETTINGS, encode({}), wait=SETTINGS_TIMEOUT, what="position check settings"
            )
            data = decode(reply.data)
        except Exception as exc:
            log.warning("No position check settings from the backend yet (%s)", type(exc).__name__)
            return False
        if not data.get("ok") or not isinstance(data.get("settings"), dict):
            log.warning("The backend sent no position check settings: %s", data.get("error"))
            return False
        value = load_position_check(data["settings"])
        if value != self.manager.position_check:
            log.info("Position check: %s", value.to_dict())
        try:
            self.manager.set_position_check(value)
        except Exception:
            log.exception("Applying the position check settings failed")
            return False
        self.position_check_loaded = True
        self.position_wake.set()
        return True

    async def read_positions(self, account_id: int) -> None:
        max_age_ms = self.manager.position_check.max_age_seconds * 1000
        request = {"account_id": account_id, "kind": "positions", "max_age_ms": max_age_ms}
        try:
            reply = await signing.request(
                self.nc, ENGINE_BOOK, encode(request), wait=POSITION_TIMEOUT, what="positions"
            )
            data = decode(reply.data)
        except Exception as exc:
            log.info("No positions of account %s from the engine (%s)", account_id, type(exc).__name__)
            data = {"state": "error", "error": f"the engine didn't answer ({type(exc).__name__})"}
        self.manager.on_positions(account_id, data)

    async def _pause(self, stop: asyncio.Event, seconds: float) -> None:
        self.position_wake.clear()
        waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(self.position_wake.wait())]
        try:
            await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()

    async def watch_positions(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._position_pass(stop)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("A position check pass failed; the next one runs as usual")
                await self._pause(stop, self.manager.position_check.every_seconds)

    async def _position_pass(self, stop: asyncio.Event) -> None:
        if not self.position_check_loaded:
            await self.load_position_check()
        await self._pause(stop, self.manager.position_check.every_seconds)
        if stop.is_set():
            return
        accounts = self.manager.position_accounts()
        if accounts:
            await asyncio.gather(*(self.read_positions(a) for a in accounts), return_exceptions=True)
