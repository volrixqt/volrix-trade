import asyncio
import inspect
import logging
from typing import Any

from fastapi import FastAPI, Request

from brokers import BROKERS
from brokers.network.route import Route
from core.telemetry.measure import measured, unwrap

from ..access.crypto import Vault
from ..domain.address import public_url
from .redaction import Scrubbing

AppSource = Request | FastAPI

MAX_ROUTED_CLIENTS = 64

log = logging.getLogger("volrix.accounts")

_closing: set[asyncio.Task] = set()


def app_of(source: AppSource) -> FastAPI:
    return source.app if isinstance(source, Request) else source


def vault(source: AppSource) -> Vault:
    return app_of(source).state.vault


class Leased:
    __slots__ = ("_client", "_leases", "_idle")

    def __init__(self, client: Any) -> None:
        idle = asyncio.Event()
        idle.set()
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_leases", 0)
        object.__setattr__(self, "_idle", idle)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not inspect.iscoroutinefunction(value):
            return value

        async def call(*args: Any, **kwargs: Any) -> Any:
            object.__setattr__(self, "_leases", self._leases + 1)
            self._idle.clear()
            try:
                return await value(*args, **kwargs)
            finally:
                object.__setattr__(self, "_leases", self._leases - 1)
                if self._leases == 0:
                    self._idle.set()

        return call

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._client, name, value)

    def __repr__(self) -> str:
        return f"Leased({self._client!r})"


async def _close(client, broker: str, leased: Leased | None = None) -> None:
    try:
        if leased is not None:
            await object.__getattribute__(leased, "_idle").wait()
        await client()
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("Couldn't close an unused %s client", broker, exc_info=True)


def _retire(client, broker: str) -> None:
    leased = client if isinstance(client, Leased) else None
    if leased is not None:
        client = object.__getattribute__(leased, "_client")
    close = getattr(unwrap(client), "aclose", None)
    if not callable(close):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_close(close, broker, leased), name=f"close {broker} client")
    _closing.add(task)
    task.add_done_callback(_closing.discard)


def broker_client(source: AppSource, broker: str, route: Route | None = None):
    if route is None:
        return Scrubbing(app_of(source).state.brokers[broker], broker)
    cache: dict = app_of(source).state.routed_brokers
    key = (broker, route)
    client = cache.pop(key, None)
    if client is None:
        while len(cache) >= MAX_ROUTED_CLIENTS:
            oldest = next(iter(cache))
            _retire(cache.pop(oldest), oldest[0])
        client = Leased(measured(BROKERS[broker](route=route), broker))
    cache[key] = client
    return Scrubbing(client, broker)


def redirect_url(broker: str) -> str:
    return f"{public_url()}/connect/{broker}"


def login_lock(source: AppSource, account_id: int) -> asyncio.Lock:
    locks: dict[int, asyncio.Lock] = app_of(source).state.login_locks
    return locks.setdefault(account_id, asyncio.Lock())
