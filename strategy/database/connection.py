from __future__ import annotations

from typing import Any


def connect_redis(url: str | None) -> Any:
    if not url:
        return None
    from core.security import credentials
    from strategy.database import resp

    name = credentials.user()
    if name is None:
        credentials.open_bus(credentials.REDIS)
        login = None
    else:
        login = (name, credentials.password(credentials.REDIS))
    return resp.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5, login=login)
