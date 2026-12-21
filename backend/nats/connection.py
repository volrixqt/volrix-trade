from __future__ import annotations

import asyncio
import logging

import nats

from core.messaging import permissions
from core.messaging.messaging import decode, encode
from core.security import credentials, signing

log = logging.getLogger("volrix.jobs")


def answered_without_a_key(subject: str) -> bool:
    return permissions.may_subscribe(permissions.STRATEGY, subject)


class Messaging:
    def __init__(self) -> None:
        self.nc = None
        self._pull_subscriptions = []

    @property
    def connected(self) -> bool:
        return self.nc is not None and self.nc.is_connected

    @property
    def usable(self) -> bool:
        return self.nc is not None and not getattr(self.nc, "is_closed", False)

    async def publish(self, subject: str, payload: dict) -> None:
        if not self.usable:
            return
        try:
            await self.nc.publish(subject, encode(payload))
        except Exception:
            log.warning("Couldn't publish %s", subject, exc_info=True)

    async def request(self, subject: str, payload: dict, wait: float = 2.0) -> dict | None:
        if not self.connected:
            return None
        try:
            if answered_without_a_key(subject):
                reply = await self.nc.request(subject, encode(payload), timeout=wait)
            else:
                reply = await signing.request(self.nc, subject, encode(payload), wait=wait)
        except Exception:
            return None
        return decode(reply.data)

    async def pull_subscribe(self, js, subject: str, **options):
        subscription = await js.pull_subscribe(subject, **options)
        self._pull_subscriptions.append(subscription)
        return subscription

    async def close(self) -> None:
        if self.nc is not None:
            for subscription in self._pull_subscriptions:
                try:
                    await subscription.unsubscribe()
                except Exception:
                    log.warning("Couldn't close a pull subscription", exc_info=True)
            self._pull_subscriptions.clear()
            try:
                await self.nc.drain()
            except Exception:
                pass


async def _connect(url: str):
    options = credentials.nats_options()
    delay = 1.0
    while True:
        try:
            return await nats.connect(
                url,
                name="backend",
                connect_timeout=5,
                max_reconnect_attempts=-1,
                reconnect_time_wait=2,
                **options,
            )
        except Exception as exc:
            log.warning(
                "NATS not reachable at %s (%s); retrying", credentials.public_url(url), credentials.reason(exc)
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
