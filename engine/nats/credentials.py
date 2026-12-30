from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime

from brokers.network.route import Route
from brokers.shared.base import Session
from core.security.access import fetch as fetch_access

from ..models.access import Access, AccountUnavailable, CredentialSource

ACCESS_WAIT = 5.0
ACCESS_TTL = 60.0

log = logging.getLogger("volrix.engine")


class NatsCredentials(CredentialSource):
    def __init__(self, nc, clock: Callable[[], float] = time.monotonic) -> None:
        self.nc = nc
        self.clock = clock
        self.cache: dict[int, Access] = {}
        self.fetched: dict[int, float] = {}

    async def get(self, account_id: int) -> Access:
        cached = self.cache.get(account_id)
        if (
            cached
            and self._usable(cached)
            and self.clock() - self.fetched.get(account_id, float("-inf")) < ACCESS_TTL
        ):
            return cached
        try:
            data = await fetch_access(self.nc, account_id, ACCESS_WAIT)
        except Exception as exc:
            cached = self.cache.get(account_id)
            if cached and self._usable(cached):
                log.warning(
                    "Couldn't read account %s's session again (%s); using the one in memory",
                    account_id,
                    type(exc).__name__,
                )
                return cached
            raise AccountUnavailable(
                f"The engine couldn't get this account's session ({type(exc).__name__})."
            ) from None
        if not data.get("ok"):
            self.invalidate(account_id)
            raise AccountUnavailable(
                data.get("error") or "This account isn't available.", str(data.get("kind") or "unavailable")
            )
        session = data["session"]
        access = Access(
            broker=data["broker"],
            credentials=data["credentials"],
            session=Session(
                access_token=session["access_token"],
                expires_at=datetime.fromisoformat(session["expires_at"]),
                client_id=session.get("client_id"),
                user_name=session.get("user_name"),
                extra=session.get("extra") or {},
            ),
            route=Route.from_dict(data.get("route")),
            settings=data.get("settings") or {},
            same_login=tuple(data.get("same_login") or ()),
        )
        self.cache[account_id] = access
        self.fetched[account_id] = self.clock()
        return access

    @staticmethod
    def _usable(access: Access) -> bool:
        return access.session.expires_at > datetime.now(access.session.expires_at.tzinfo)

    def invalidate(self, account_id: int) -> None:
        self.cache.pop(account_id, None)
        self.fetched.pop(account_id, None)

    def forget_all(self) -> None:
        self.fetched.clear()
