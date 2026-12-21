from __future__ import annotations

import asyncio
import contextlib
import importlib.util
from collections.abc import AsyncIterator
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

from .route import Route, routed

KEEPALIVE = httpx.Limits(max_connections=50, max_keepalive_connections=20, keepalive_expiry=60.0)
HTTP2 = importlib.util.find_spec("h2") is not None


def no_cookies() -> CookieJar:
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


def http_client(
    transport: httpx.AsyncBaseTransport | None, route: Route | None, **kwargs: Any
) -> httpx.AsyncClient:
    kwargs.setdefault("trust_env", False)
    return httpx.AsyncClient(transport=routed(transport, route), **kwargs)


class Pool:
    def __init__(
        self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None, **options: Any
    ):
        self._transport = transport
        self.route = route
        self._options = options
        self._clients: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}

    def _get(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        held = self._clients.get(id(loop))
        if held is not None and held[0] is loop and not held[1].is_closed:
            return held[1]
        for key, (old, _) in list(self._clients.items()):
            if old.is_closed():
                del self._clients[key]
        client = httpx.AsyncClient(
            transport=routed(self._transport, self.route, limits=KEEPALIVE, http2=HTTP2),
            limits=KEEPALIVE,
            cookies=no_cookies(),
            **{"trust_env": False, "http2": HTTP2, **self._options},
        )
        self._clients[id(loop)] = (loop, client)
        return client

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[httpx.AsyncClient]:
        yield self._get()

    async def aclose(self) -> None:
        clients = [client for _, client in self._clients.values()]
        self._clients.clear()
        for client in clients:
            await client.aclose()
