from __future__ import annotations

from datetime import UTC, datetime, timedelta

from brokers.network.route import Route
from brokers.shared.base import Session
from core.security.access import fetch as fetch_access

from ..download.records import AccessUnavailable, Grant


class NatsGrants:
    def __init__(self, nc) -> None:
        self.nc = nc
        self.cache: dict[int, Grant] = {}

    async def __call__(self, account_id: int, refresh: bool = False) -> Grant:
        cached = self.cache.get(account_id)
        if cached and not refresh and cached.session.expires_at > datetime.now(UTC):
            return cached
        try:
            data = await fetch_access(self.nc, account_id, 10)
        except Exception as exc:
            raise AccessUnavailable(f"The backend didn't answer ({type(exc).__name__}).") from None
        if not data.get("ok"):
            self.cache.pop(account_id, None)
            raise AccessUnavailable(data.get("error") or "This account isn't available.")
        session = data["session"]
        expires = session.get("expires_at")
        expires_at = datetime.fromisoformat(expires) if expires else datetime.now(UTC) + timedelta(hours=12)
        grant = Grant(
            broker=data["broker"],
            credentials=data["credentials"],
            session=Session(
                access_token=session["access_token"],
                expires_at=expires_at,
                client_id=session.get("client_id"),
                user_name=session.get("user_name"),
                extra=session.get("extra") or {},
            ),
            route=Route.from_dict(data.get("route")),
        )
        self.cache[account_id] = grant
        return grant

    def invalidate(self, account_id: int | None = None) -> None:
        if account_id is None:
            self.cache.clear()
        else:
            self.cache.pop(account_id, None)
