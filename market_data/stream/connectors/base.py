from __future__ import annotations

import asyncio
import logging
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from core.marketdata.ticks import Tick, TickBatch, source_name

log = logging.getLogger("volrix.stream.connector")

IDLE = "idle"
CONNECTING = "connecting"
STREAMING = "streaming"
BACKOFF = "backoff"
NO_SESSION = "no_session"
STOPPED = "stopped"


MAX_FRAME = 4 * 1024 * 1024
SMALL_FRAME = 1024 * 1024
TOO_BIG = 1009

INDICES = frozenset({"NSE_INDEX", "BSE_INDEX", "MCX_INDEX"})
DERIVATIVES = frozenset({"NSE_FO", "BSE_FO", "MCX_FO"})


def seconds_ms(value: int | None) -> int | None:
    return value * 1000 if value and value > 0 else None


def oversize(exc: BaseException) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if type(exc).__name__ == "PayloadTooBig":
            return True
        for frame in (getattr(exc, "sent", None), getattr(exc, "rcvd", None)):
            if getattr(frame, "code", None) == TOO_BIG:
                return True
        exc = exc.__cause__ or exc.__context__
    return False


class FeedRejected(ConnectionError):
    def __init__(self, message: str, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth


def disconnected(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionError) and not isinstance(exc, FeedRejected):
        return True
    return any(kind.__name__ == "ConnectionClosed" for kind in type(exc).__mro__)


@dataclass(frozen=True, slots=True)
class Subscription:
    key: str
    token: str
    exchange: str = ""
    symbol: str = ""
    lot_size: int = 0


@dataclass(frozen=True)
class AccountAccess:
    account_id: int
    broker: str
    credentials: dict[str, str]
    access_token: str
    client_id: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


class AccessUnavailable(Exception):
    pass


AccessProvider = Callable[[int, bool], Awaitable[AccountAccess]]


class HubInput(Protocol):
    def put(self, batch: TickBatch) -> bool: ...

    async def room(self) -> None: ...


@dataclass
class ConnectorOptions:
    open_interest: bool = True
    watchdog_seconds: float = 15.0
    backoff_initial: float = 1.0
    backoff_max: float = 30.0
    no_session_retry: float = 60.0
    raw_queue: int = 2000


@dataclass
class ConnectorHealth:
    name: str
    account_id: int
    broker: str
    index: int
    state: str
    instruments: int
    capacity: int
    ticks: int
    frames: int
    last_tick_at: float | None
    last_message_at: float | None
    connected_since: float | None
    reconnects: int
    epoch: int
    queued: int
    error: str | None
    ticks_per_s: float = 0.0
    waits: int = 0
    oversize: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def up(self) -> bool:
        return self.state == STREAMING


class Connector(ABC):
    broker: str = ""
    per_connection: int = 0
    exclusive_socket: bool = False
    epoch: int = 0

    def __init__(
        self,
        account_id: int,
        index: int,
        access: AccessProvider,
        sink: HubInput,
        options: ConnectorOptions | None = None,
    ) -> None:
        self.account_id = account_id
        self.index = index
        self.access = access
        self.sink = sink
        self.room_for = getattr(sink, "room", None)
        self.options = options or ConnectorOptions()
        self.source = source_name(self.broker, account_id)
        self.name = f"{self.source}/{index}"
        self.subscriptions: dict[str, Subscription] = {}

    @property
    def capacity(self) -> int:
        return self.per_connection

    @property
    def room(self) -> int:
        return self.capacity - len(self.subscriptions)

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def subscribe(self, items: list[Subscription]) -> None: ...

    @abstractmethod
    async def unsubscribe(self, keys: list[str]) -> None: ...

    @abstractmethod
    def health(self) -> ConnectorHealth: ...

    def restart(self, reason: str) -> None:
        return None


class WebSocketConnector(Connector):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.state = IDLE
        self.ws = None
        self.task: asyncio.Task | None = None
        self.parser: asyncio.Task | None = None
        self.raw: asyncio.Queue = asyncio.Queue(self.options.raw_queue)
        self.epoch = 0
        self.ticks = 0
        self.frames = 0
        self.waits = 0
        self.reconnects = 0
        self.oversize = 0
        self.error: str | None = None
        self.last_tick_at: float | None = None
        self.last_message_at: float | None = None
        self.connected_since: float | None = None
        self.stopping = False
        self.rate_mark = (time.monotonic(), 0)
        self.rate = 0.0
        self.lock = asyncio.Lock()
        self.transmitted: dict[str, Subscription] = {}
        self.discarded_frames = 0

    text_frames = False
    max_frame = MAX_FRAME
    heartbeat_seconds = 0.0
    ws_ping_interval: float | None = 20.0
    quiet_ping = False

    @abstractmethod
    def url(self, access: AccountAccess) -> str: ...

    async def endpoint(self, access: AccountAccess) -> str:
        return self.url(access)

    def headers(self, access: AccountAccess) -> dict[str, str]:
        return {}

    @abstractmethod
    def subscribe_messages(self, items: list[Subscription]) -> list[str | bytes]: ...

    @abstractmethod
    def unsubscribe_messages(self, items: list[Subscription]) -> list[str | bytes]: ...

    @abstractmethod
    def parse(self, message: bytes, recv_ms: int) -> list[Tick]: ...

    def on_text(self, message: str) -> None:
        log.info("%s: %s", self.name, message[:300])

    async def on_connect(self, ws, access: AccountAccess) -> None:
        return None

    def heartbeat_message(self) -> str | bytes | None:
        return None

    def is_auth_failure(self, exc: BaseException) -> bool:
        return False

    async def start(self) -> None:
        if self.task is None or self.task.done():
            self.stopping = False
            self.task = asyncio.create_task(self._run(), name=f"connector {self.name}")
            self.parser = asyncio.create_task(self._parse_loop(), name=f"parser {self.name}")

    async def stop(self) -> None:
        self.stopping = True
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.parser is not None:
            if not self.parser.done():
                try:
                    await asyncio.wait_for(self.raw.join(), 3)
                except TimeoutError:
                    log.warning("%s: parser drain timed out", self.name)
            self.parser.cancel()
            await asyncio.gather(self.parser, return_exceptions=True)
        while not self.raw.empty():
            self.raw.get_nowait()
            self.raw.task_done()
            self.discarded_frames += 1
        self.task = self.parser = None
        self.transmitted.clear()
        self.state = STOPPED
        self.connected_since = None

    def fresh(self, items: list[Subscription]) -> list[Subscription]:
        return [i for i in items if i.key not in self.subscriptions][: max(self.room, 0)]

    async def subscribe(self, items: list[Subscription]) -> None:
        async with self.lock:
            fresh = self.fresh(items)
            if not fresh:
                return
            additions = {item.key: item for item in fresh}
            self.subscriptions.update(additions)
            try:
                if await self._send(self.subscribe_messages(fresh)):
                    self.transmitted.update(additions)
            except Exception as exc:
                if not disconnected(exc):
                    self._roll_back(additions, fresh)
                    raise
                log.warning(
                    "%s: connection lost while subscribing %d instruments; they are sent on reconnect",
                    self.name,
                    len(fresh),
                )
            except asyncio.CancelledError:
                self._roll_back(additions, fresh)
                raise

    def _roll_back(self, additions: dict[str, Subscription], fresh: list[Subscription]) -> None:
        for key in additions:
            self.subscriptions.pop(key, None)
        self.unsubscribe_messages(fresh)

    async def unsubscribe(self, keys: list[str]) -> None:
        async with self.lock:
            gone = [self.subscriptions.pop(k) for k in keys if k in self.subscriptions]
            if gone:
                await self._send(self.unsubscribe_messages(gone))
                for item in gone:
                    self.transmitted.pop(item.key, None)

    async def _send(self, messages: list[str | bytes]) -> bool:
        ws = self.ws
        if ws is None or self.state != STREAMING:
            return False
        try:
            for message in messages:
                await ws.send(message)
            if ws is not self.ws:
                raise ConnectionError("Connection changed during subscription")
        except (Exception, asyncio.CancelledError):
            if hasattr(ws, "close"):
                self.restart("subscription failed")
            raise
        return True

    def health(self) -> ConnectorHealth:
        now = time.monotonic()
        mark, count = self.rate_mark
        if now - mark >= 2:
            self.rate = (self.ticks - count) / (now - mark)
            self.rate_mark = (now, self.ticks)
        return ConnectorHealth(
            name=self.name,
            account_id=self.account_id,
            broker=self.broker,
            index=self.index,
            state=self.state,
            instruments=len(self.subscriptions),
            capacity=self.capacity,
            ticks=self.ticks,
            frames=self.frames,
            last_tick_at=self.last_tick_at,
            last_message_at=self.last_message_at,
            connected_since=self.connected_since,
            reconnects=self.reconnects,
            epoch=self.epoch,
            queued=self.raw.qsize(),
            extra={"discarded_frames": self.discarded_frames} if self.discarded_frames else {},
            error=self.error,
            ticks_per_s=round(self.rate, 1),
            waits=self.waits,
            oversize=self.oversize,
        )

    async def _run(self) -> None:
        import websockets

        delay = self.options.backoff_initial
        refresh = False
        while not self.stopping:
            self.state = CONNECTING
            try:
                access = await self.access(self.account_id, refresh)
            except AccessUnavailable as exc:
                self.state = NO_SESSION
                self.error = str(exc)
                log.warning("%s: no session (%s)", self.name, exc)
                await asyncio.sleep(self.options.no_session_retry)
                refresh = True
                continue
            try:
                endpoint = await self.endpoint(access)
                async with websockets.connect(
                    endpoint,
                    additional_headers=self.headers(access) or None,
                    max_size=self.max_frame,
                    ping_interval=self.ws_ping_interval,
                    ping_timeout=20 if self.ws_ping_interval else None,
                    open_timeout=15,
                    close_timeout=3,
                ) as ws:
                    self.epoch += 1
                    await self.on_connect(ws, access)
                    async with self.lock:
                        self.ws = ws
                        self.connected_since = time.monotonic()
                        self.last_message_at = time.monotonic()
                        self.error = None
                        if self.subscriptions:
                            for message in self.subscribe_messages(list(self.subscriptions.values())):
                                await ws.send(message)
                        self.transmitted.update(self.subscriptions)
                        self.state = STREAMING
                    log.info("%s: connected, %d instruments", self.name, len(self.subscriptions))
                    delay = self.options.backoff_initial
                    refresh = False
                    beat = (
                        asyncio.create_task(self._heartbeat(ws), name=f"heartbeat {self.name}")
                        if self.heartbeat_seconds > 0
                        else None
                    )
                    try:
                        await self._read(ws)
                    finally:
                        if beat is not None:
                            beat.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"[:300]
                if oversize(exc):
                    self.oversize += 1
                    self.error = f"A frame was larger than {self.max_frame} bytes; reconnecting."
                refresh = self.is_auth_failure(exc)
                log.warning("%s: disconnected (%s)", self.name, self.error)
            finally:
                self.ws = None
                self.transmitted.clear()
                self.connected_since = None
            if self.stopping:
                break
            self.state = BACKOFF
            self.reconnects += 1
            await asyncio.sleep(delay * (0.8 + 0.4 * random.random()))
            delay = min(delay * 2, self.options.backoff_max)

    def restart(self, reason: str) -> None:
        ws = self.ws
        if ws is None:
            return
        log.warning("%s: reconnecting (%s)", self.name, reason)
        self.closing = asyncio.create_task(ws.close(), name=f"restart {self.name}")

    async def _heartbeat(self, ws) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            message = self.heartbeat_message()
            if message is None:
                continue
            async with self.lock:
                try:
                    await ws.send(message)
                except Exception:
                    return

    async def _read(self, ws) -> None:
        watchdog = self.options.watchdog_seconds
        while True:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=watchdog)
            except TimeoutError:
                if not self.quiet_ping:
                    raise ConnectionError(f"no data or heartbeat for {watchdog:.0f}s") from None
                await self._alive(ws, watchdog)
                continue
            self.last_message_at = time.monotonic()
            if isinstance(message, str):
                if not self.text_frames:
                    self.on_text(message)
                    continue
                message = message.encode()
            item = (message, int(time.time() * 1000), self.epoch)
            try:
                self.raw.put_nowait(item)
            except asyncio.QueueFull:
                self.waits += 1
                try:
                    await self.raw.put(item)
                except asyncio.CancelledError:
                    self.discarded_frames += 1
                    raise

    async def _alive(self, ws, seconds: float) -> None:
        try:
            pong = await ws.ping()
            await asyncio.wait_for(pong, timeout=seconds)
        except TimeoutError:
            raise ConnectionError(f"no data for {seconds:.0f}s and no pong") from None
        self.last_message_at = time.monotonic()

    async def _parse_loop(self) -> None:
        while True:
            message, recv_ms, epoch = await self.raw.get()
            try:
                if epoch != self.epoch:
                    self.discarded_frames += 1
                    continue
                try:
                    ticks = self.parse(message, recv_ms)
                except Exception:
                    log.exception("%s: couldn't parse a frame of %d bytes", self.name, len(message))
                    continue
                if not ticks:
                    continue
                if not self.options.open_interest:
                    for tick in ticks:
                        tick.oi = None
                self.frames += 1
                self.ticks += len(ticks)
                self.last_tick_at = time.monotonic()
                self.sink.put(TickBatch(self.name, self.account_id, epoch, ticks))
                if self.room_for is not None and not self.stopping:
                    await self.room_for()
            finally:
                self.raw.task_done()


ConnectorFactory = Callable[..., Connector]
