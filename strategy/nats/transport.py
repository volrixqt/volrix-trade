from __future__ import annotations

import asyncio
import concurrent.futures
import importlib
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from core.messaging.messaging import (
    CALENDAR_EXPIRIES,
    CALENDAR_SNAPSHOT,
    CALENDAR_UPDATED,
    HISTORY_CANDLES,
    HISTORY_CONTINUOUS,
    HISTORY_DAILY,
    LEGS_RPC,
    MD_MINUTE_EXCHANGE,
    STRATEGY_EVENT,
    decode,
    encode,
)

log = logging.getLogger("volrix.strategy.transport")

OUTBOX_LIMIT = 20_000
LEG_TIMEOUT = 3.0
LEG_RETRIES = 3
NO_RESPONDER_PAUSE = 0.3
STRATEGY_OPS = frozenset({"sync", "squareoff", "archive"})
TIMINGS_KEPT = 200


STRATEGY_REQUESTS = frozenset(
    {LEGS_RPC, HISTORY_CANDLES, HISTORY_CONTINUOUS, HISTORY_DAILY, CALENDAR_SNAPSHOT, CALENDAR_EXPIRIES}
)
MINUTE_PREFIX = MD_MINUTE_EXCHANGE.format(exchange="")


class RequestTimeout(Exception):
    pass


class SubjectRefused(PermissionError):
    pass


def strategy_subjects(strategy_id: str) -> Callable[[str, str], bool]:
    own_event = STRATEGY_EVENT.format(strategy_id=strategy_id)

    def allowed(kind: str, subject: str) -> bool:
        if not isinstance(subject, str) or "*" in subject or ">" in subject or " " in subject:
            return False
        if kind == "request":
            return subject in STRATEGY_REQUESTS
        if kind == "publish":
            return subject == own_event
        if kind == "subscribe":
            if subject == CALENDAR_UPDATED:
                return True
            exchange = subject.removeprefix(MINUTE_PREFIX)
            return subject.startswith(MINUTE_PREFIX) and exchange.isalnum() and exchange.isupper()
        return False

    return allowed


def allow_everything(kind: str, subject: str) -> bool:
    return True


policy: list[Callable[[str, str], bool]] = [allow_everything]


def restrict_subjects(strategy_id: str) -> None:
    policy[:] = [strategy_subjects(str(strategy_id))]


def check_subject(kind: str, subject: str) -> None:
    if not policy[0](kind, subject):
        raise SubjectRefused(f"A strategy process can't {kind} on {subject!r}.")


class Transport:
    def __init__(self, url: str, name: str = "strategy") -> None:
        self.url = url
        self.name = name
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, name="nats", daemon=True)
        self.nc = None
        self.js = None
        self.outbox: asyncio.Queue | None = None
        self.publishing: asyncio.Task | None = None
        self.pending = 0
        self.dropped = 0
        self.pending_lock = threading.Lock()
        self.closed = False

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def _connect(self) -> None:
        import nats

        from core.security import credentials

        options = credentials.nats_options()
        delay = 1.0
        while True:
            try:
                self.nc = await nats.connect(
                    self.url,
                    name=self.name,
                    connect_timeout=5,
                    max_reconnect_attempts=-1,
                    reconnect_time_wait=2,
                    pending_size=64 * 1024 * 1024,
                    **options,
                )
                break
            except Exception as exc:
                log.warning(
                    "NATS not reachable at %s (%s); retrying",
                    credentials.public_url(self.url),
                    credentials.reason(exc),
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 15)
        self.js = self.nc.jetstream()
        self.outbox = asyncio.Queue()
        self.publishing = asyncio.create_task(self._publish_loop(), name="publish")

    def open(self, stop: Callable[[], bool] | None = None) -> bool:
        self.thread.start()
        future = asyncio.run_coroutine_threadsafe(self._connect(), self.loop)
        while True:
            try:
                future.result(0.2)
                return True
            except concurrent.futures.TimeoutError:
                if stop is not None and stop():
                    future.cancel()
                    return False

    @property
    def connected(self) -> bool:
        return self.nc is not None and self.nc.is_connected

    def _submit(self, coro, timeout: float):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise

    def request(self, subject: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return decode(self.request_bytes(subject, payload, timeout))

    def request_bytes(self, subject: str, payload: dict[str, Any], timeout: float) -> bytes:
        check_subject("request", subject)
        try:
            return self._submit(self._request_bytes(subject, payload, timeout), timeout + 2)
        except concurrent.futures.TimeoutError:
            raise RequestTimeout(f"No answer on {subject} within {timeout:g} s.") from None

    async def request_async(self, subject: str, payload: dict[str, Any], seconds: float) -> dict[str, Any]:
        check_subject("request", subject)
        return decode(await self._request_bytes(subject, payload, seconds))

    async def _request_bytes(self, subject: str, payload: dict[str, Any], seconds: float) -> bytes:
        import nats.errors

        if self.nc is None:
            raise RequestTimeout(f"Not connected to NATS ({subject}).")
        try:
            async with asyncio.timeout(seconds + 2):
                message = await self.nc.request(subject, encode(payload), timeout=seconds)
        except nats.errors.NoRespondersError:
            raise RequestTimeout(f"Nothing answers on {subject}.") from None
        except (nats.errors.TimeoutError, TimeoutError):
            raise RequestTimeout(f"No answer on {subject} within {seconds:g} s.") from None
        except nats.errors.Error as exc:
            raise RequestTimeout(f"Request on {subject} failed ({type(exc).__name__}).") from None
        return message.data

    def publish(
        self,
        subject: str,
        payload: dict[str, Any] | bytes,
        msg_id: str | None = None,
        jetstream: bool = False,
    ) -> None:
        check_subject("publish", subject)
        if self.nc is None or self.closed:
            return
        data = payload if isinstance(payload, bytes) else encode(payload)
        headers = {"Nats-Msg-Id": msg_id} if msg_id else None
        if not jetstream:
            asyncio.run_coroutine_threadsafe(self._core_publish(subject, data, headers), self.loop)
            return
        with self.pending_lock:
            if self.pending >= OUTBOX_LIMIT:
                self.dropped += 1
                return
            self.pending += 1
        self.loop.call_soon_threadsafe(self.outbox.put_nowait, (subject, data, headers))

    async def _core_publish(self, subject: str, data: bytes, headers: dict | None) -> None:
        try:
            await self.nc.publish(subject, data, headers=headers)
        except Exception as exc:
            log.warning("Publishing on %s failed (%s)", subject, type(exc).__name__)

    async def _publish_loop(self) -> None:
        while True:
            subject, data, headers = await self.outbox.get()
            delay = 0.5
            while True:
                try:
                    await self.js.publish(subject, data, headers=headers, timeout=5)
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("Publishing on %s failed (%s); retrying", subject, type(exc).__name__)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 10)
            with self.pending_lock:
                self.pending -= 1

    def subscribe(self, subject: str, callback: Callable[[bytes, dict[str, str] | None], None]) -> None:
        check_subject("subscribe", subject)

        async def handler(message) -> None:
            try:
                callback(message.data, message.headers)
            except Exception:
                log.exception("Handling a message on %s failed", subject)

        self._submit(self.nc.subscribe(subject, cb=handler), 10)

    def flush(self, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.pending_lock:
                if self.pending <= 0:
                    return True
            time.sleep(0.02)
        return False

    async def _shutdown(self) -> None:
        if self.publishing is not None:
            self.publishing.cancel()
        if self.nc is not None:
            try:
                await asyncio.wait_for(self.nc.drain(), 2)
            except Exception:
                try:
                    await self.nc.close()
                except Exception:
                    pass

    def close(self, timeout: float = 3.0) -> None:
        if self.closed:
            return
        self.flush(timeout)
        self.closed = True
        if self.thread.is_alive():
            try:
                self._submit(self._shutdown(), timeout)
            except Exception:
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout)


class NatsLegClient:
    def __init__(
        self,
        transport: Any,
        strategy_id: str,
        run_id: str,
        timeout: float = LEG_TIMEOUT,
        retries: int = LEG_RETRIES,
        pause: float = NO_RESPONDER_PAUSE,
        lineage: tuple[str, str] = ("", ""),
    ) -> None:
        self.transport = transport
        identity = (str(strategy_id), str(run_id))
        owner = {
            name: str(value)
            for name, value in zip(("strategy_uid", "strategy_created_at"), lineage, strict=True)
            if value
        }
        self._identity = lambda: identity
        self._lineage = lambda: owner
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self.timings: deque[tuple[str, int, int]] = deque(maxlen=TIMINGS_KEPT)

    @property
    def strategy_id(self) -> str:
        return self._identity()[0]

    @property
    def run_id(self) -> str:
        return self._identity()[1]

    def take_timings(self) -> list[tuple[str, int, int]]:
        found = []
        while True:
            try:
                found.append(self.timings.popleft())
            except IndexError:
                return found

    def new_cmd_id(self) -> str:
        return f"st:{self.run_id}:{uuid.uuid4().hex[:16]}"

    def payload(self, op: str, fields: dict[str, Any]) -> dict[str, Any]:
        return {
            **fields,
            **self._lineage(),
            "op": op,
            "cmd_id": self.new_cmd_id(),
            "strategy_id": self.strategy_id,
        }

    def checked(self, op: str, reply: dict[str, Any]) -> dict[str, Any]:
        if not reply.get("ok"):
            sdk = importlib.import_module("strategy.sdk")
            raise sdk.LegError(str(reply.get("error") or f"The leg handler refused {op}."))
        return reply

    def unavailable(self, op: str, last: str) -> Exception:
        sdk = importlib.import_module("strategy.sdk")
        return sdk.LegUnavailable(f"The leg handler didn't answer {op} ({last})")

    def timed(self, op: str, sent_ms: int, first: float) -> None:
        self.timings.append((op, sent_ms, round((time.perf_counter() - first) * 1000)))

    def start_sync(self) -> concurrent.futures.Future[dict[str, Any]]:
        return asyncio.run_coroutine_threadsafe(self._sync(), self.transport.loop)

    async def _sync(self) -> dict[str, Any]:
        payload = self.payload("sync", {})
        last = ""
        sent_ms = int(time.time() * 1000)
        first = time.perf_counter()
        for attempt in range(self.retries + 1):
            started = time.monotonic()
            try:
                reply = await self.transport.request_async(LEGS_RPC, payload, self.timeout)
            except RequestTimeout as exc:
                last = str(exc)
                if attempt < self.retries and time.monotonic() - started < self.pause:
                    await asyncio.sleep(self.pause)
                continue
            self.timed("sync", sent_ms, first)
            return self.checked("sync", reply)
        raise self.unavailable("sync", last)

    def call(self, op: str, **fields: Any) -> dict[str, Any]:
        payload = self.payload(op, fields)
        last = ""
        sent_ms = int(time.time() * 1000)
        first = time.perf_counter()
        for attempt in range(self.retries + 1):
            started = time.monotonic()
            try:
                reply = self.transport.request(LEGS_RPC, payload, self.timeout)
            except RequestTimeout as exc:
                last = str(exc)
                if attempt < self.retries and time.monotonic() - started < self.pause:
                    time.sleep(self.pause)
                continue
            self.timed(f"{op}:{len(fields['legs'])}" if op == "add_many" else op, sent_ms, first)
            return self.checked(op, reply)
        raise self.unavailable(op, last)
