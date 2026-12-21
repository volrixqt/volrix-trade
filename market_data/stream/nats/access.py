from __future__ import annotations

from datetime import UTC, datetime

from core.security.access import fetch as fetch_access

from ..connectors import AccessUnavailable, AccountAccess


class NatsAccess:
    def __init__(self, nc) -> None:
        self.nc = nc
        self.cache: dict[int, tuple[AccountAccess, datetime]] = {}

    async def __call__(self, account_id: int, refresh: bool = False) -> AccountAccess:
        cached = self.cache.get(account_id)
        if cached and not refresh and cached[1] > datetime.now(UTC):
            return cached[0]
        try:
            data = await fetch_access(self.nc, account_id, 10)
        except Exception as exc:
            raise AccessUnavailable(f"The backend didn't answer ({type(exc).__name__}).") from None
        if not data.get("ok"):
            self.cache.pop(account_id, None)
            raise AccessUnavailable(data.get("error") or "This account isn't available.")
        session = data["session"]
        access = AccountAccess(
            account_id=account_id,
            broker=data["broker"],
            credentials=data["credentials"],
            access_token=session["access_token"],
            client_id=session.get("client_id"),
            extra=session.get("extra") or {},
        )
        self.cache[account_id] = (access, datetime.fromisoformat(session["expires_at"]))
        return access

    def invalidate(self, account_id: int | None = None) -> None:
        if account_id is None:
            self.cache.clear()
        else:
            self.cache.pop(account_id, None)
