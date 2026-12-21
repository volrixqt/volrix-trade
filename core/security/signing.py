from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import itertools
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import nats.errors

from core.messaging.messaging import encode
from core.security.keys import MissingKey, derive

log = logging.getLogger("volrix.signing")

SIG = "Volrix-Sig"
TS = "Volrix-Ts"
PURPOSE = "nats-signing"
REPLY_PURPOSE = "nats-replies"
STATUS = "Status"
SIGNED_PREFIXES = ("orders.", "internal.", "jobs.", "legs.", "updates.", "strategy.", "events.")
MAX_AGE = 300.0
NOT_SIGNED = "Only Volrix services can ask for this."


ALLOW_ENV = "VOLRIX_ALLOW_UNSIGNED"


def allow_unsigned() -> bool:
    return (os.environ.get(ALLOW_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


def accepted(message: Any, max_age: float | None = None, what: str = "message") -> bool:
    if verified(message, max_age):
        return True
    if allow_unsigned():
        log.warning(
            "Accepted an unsigned %s on %s because %s is set", what, getattr(message, "subject", "?"), ALLOW_ENV
        )
        return True
    return False


STARTED_AT = datetime.now(UTC)


def stored_before_start(message: Any, started: datetime = STARTED_AT) -> bool:
    try:
        stamp = message.metadata.timestamp
    except Exception:
        return False
    if not isinstance(stamp, datetime):
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp < started


def accepted_or_older(message: Any, what: str = "job", started: datetime = STARTED_AT) -> bool:
    if verified(message):
        return True
    if stored_before_start(message, started):
        log.info(
            "Accepted an unsigned %s on %s stored before this service started",
            what,
            getattr(message, "subject", "?"),
        )
        return True
    return accepted(message, what=what)


def key() -> bytes | None:
    try:
        return derive(PURPOSE)
    except MissingKey:
        return None


def mac(secret: bytes, subject: str, data: bytes, stamp: str) -> str:
    digest = hmac.new(secret, b"v1\n" + subject.encode() + b"\n" + stamp.encode() + b"\n" + data, hashlib.sha256)
    return base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")


def signed_headers(
    secret: bytes, subject: str, data: bytes, headers: dict[str, str] | None = None, now: float | None = None
) -> dict[str, str]:
    stamp = f"{(time.time() if now is None else now):.3f}"
    out = dict(headers or {})
    out[TS] = stamp
    out[SIG] = mac(secret, subject, data or b"", stamp)
    return out


def sign(subject: str, data: bytes, headers: dict[str, str] | None = None) -> dict[str, str] | None:
    secret = key()
    if secret is None:
        return headers
    return signed_headers(secret, subject, data, headers)


def verify(
    subject: str,
    data: bytes,
    headers: dict[str, str] | None,
    max_age: float | None = None,
    now: float | None = None,
    secret: bytes | None = None,
) -> bool:
    if not headers:
        return False
    signature = headers.get(SIG)
    stamp = headers.get(TS)
    if not signature or not stamp:
        return False
    secret = secret if secret is not None else key()
    if secret is None:
        return False
    if not hmac.compare_digest(mac(secret, subject, data or b"", stamp), signature):
        return False
    if max_age is not None:
        try:
            age = (time.time() if now is None else now) - float(stamp)
        except ValueError:
            return False
        if abs(age) > max_age:
            return False
    return True


def verified(message: Any, max_age: float | None = None) -> bool:
    subject = getattr(message, "subject", None)
    data = getattr(message, "data", None)
    if not isinstance(subject, str) or not isinstance(data, bytes | bytearray):
        return False
    return verify(subject, bytes(data), getattr(message, "headers", None), max_age)


def signed_at(message: Any) -> float | None:
    headers = getattr(message, "headers", None)
    if not headers or not headers.get(SIG):
        return None
    try:
        stamp = float(headers.get(TS))
    except (TypeError, ValueError):
        return None
    return stamp if stamp == stamp and abs(stamp) != float("inf") else None


def reply_key() -> bytes | None:
    try:
        return derive(REPLY_PURPOSE)
    except MissingKey:
        return None


def reply_mac(secret: bytes, asked: str, inbox: str, data: bytes, stamp: str) -> str:
    digest = hmac.new(
        secret,
        b"reply v1\n" + asked.encode() + b"\n" + inbox.encode() + b"\n" + stamp.encode() + b"\n" + data,
        hashlib.sha256,
    )
    return base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")


def reply_headers(secret: bytes, asked: str, inbox: str, data: bytes, now: float | None = None) -> dict[str, str]:
    stamp = f"{(time.time() if now is None else now):.3f}"
    return {TS: stamp, SIG: reply_mac(secret, asked, inbox, data or b"", stamp)}


def reply_verified(
    message: Any,
    asked: str,
    max_age: float | None = MAX_AGE,
    now: float | None = None,
    secret: bytes | None = None,
) -> bool:
    inbox = getattr(message, "subject", None)
    data = getattr(message, "data", None)
    headers = getattr(message, "headers", None)
    if not isinstance(inbox, str) or not isinstance(data, bytes | bytearray) or not headers:
        return False
    signature = headers.get(SIG)
    stamp = headers.get(TS)
    if not signature or not stamp:
        return False
    secret = secret if secret is not None else reply_key()
    if secret is None:
        return False
    if not hmac.compare_digest(reply_mac(secret, asked, inbox, bytes(data), stamp), signature):
        return False
    if max_age is not None:
        try:
            age = (time.time() if now is None else now) - float(stamp)
        except ValueError:
            return False
        if not abs(age) <= max_age:
            return False
    return True


class ReplyUnverified(nats.errors.TimeoutError):
    def __str__(self) -> str:
        return "nats: no reply signed by a Volrix service"


class ReplyMux:
    def __init__(self, nc: Any) -> None:
        self.nc = nc
        self.prefix = ""
        self.waiting: dict[str, Callable[[Any], Awaitable[None]]] = {}
        self.count = itertools.count(1)
        self.subscription: Any = None
        self.opening: asyncio.Lock = asyncio.Lock()

    async def open(self) -> None:
        if self.subscription is not None:
            return
        async with self.opening:
            if self.subscription is None:
                self.prefix = self.nc.new_inbox()
                self.subscription = await self.nc.subscribe(f"{self.prefix}.*", cb=self.route)

    async def route(self, message: Any) -> None:
        handler = self.waiting.get(getattr(message, "subject", ""))
        if handler is not None:
            await handler(message)

    async def inbox(self, handler: Callable[[Any], Awaitable[None]]) -> str:
        await self.open()
        inbox = f"{self.prefix}.{next(self.count)}"
        self.waiting[inbox] = handler
        return inbox

    def done(self, inbox: str) -> None:
        self.waiting.pop(inbox, None)


def reply_mux(nc: Any) -> ReplyMux:
    mux = getattr(nc, "volrix_replies", None)
    if mux is None:
        mux = ReplyMux(nc)
        nc.volrix_replies = mux
    return mux


async def request(nc: Any, subject: str, payload: bytes = b"", wait: float = 2.0, what: str = "reply") -> Any:
    secret = reply_key()
    loose = allow_unsigned()
    answer: asyncio.Future = asyncio.get_running_loop().create_future()
    seen = {"bad": 0, "absent": 0}

    async def on_reply(message: Any) -> None:
        if answer.done():
            return
        if secret is not None and reply_verified(message, subject, secret=secret):
            answer.set_result(message)
            return
        headers = getattr(message, "headers", None)
        absent = bool(headers) and headers.get(STATUS) is not None
        if loose:
            if absent:
                answer.set_exception(nats.errors.NoRespondersError())
                return
            log.warning("Accepted an unsigned %s to %s because %s is set", what, subject, ALLOW_ENV)
            answer.set_result(message)
            return
        if absent:
            seen["absent"] += 1
            return
        seen["bad"] += 1
        if seen["bad"] == 1:
            log.warning("Ignored a %s to %s that no Volrix service signed; still waiting", what, subject)

    mux = reply_mux(nc)
    inbox = await mux.inbox(on_reply)
    try:
        await nc.publish(subject, payload, reply=inbox)
        try:
            return await asyncio.wait_for(answer, wait)
        except TimeoutError:
            if seen["bad"]:
                raise ReplyUnverified from None
            if seen["absent"]:
                raise nats.errors.NoRespondersError from None
            raise nats.errors.TimeoutError from None
    finally:
        mux.done(inbox)


def install(nc: Any) -> bool:
    if getattr(nc, "volrix_signing", False):
        return True
    secret = key()
    if secret is None:
        log.error(
            "No VOLRIX_SERVICE_KEY: this service's messages aren't signed, so the engine refuses its "
            "orders and the backend its requests. Start it with docker compose, whose keys service creates "
            "the key, or set VOLRIX_SERVICE_KEY."
        )
        return False
    original = nc.publish

    async def publish(subject: str, payload: bytes = b"", reply: str = "", headers: dict | None = None) -> None:
        if subject.startswith(SIGNED_PREFIXES):
            headers = signed_headers(secret, subject, payload, headers)
        await original(subject, payload, reply=reply, headers=headers)

    nc.publish = publish
    base = getattr(nc, "msg_class", None)
    answers = reply_key()
    if isinstance(base, type) and answers is not None:
        nc.msg_class = signed_replies(base, answers, original)
    nc.volrix_signing = True
    return True


def signed_replies(base: type, secret: bytes, publish: Callable[..., Awaitable[None]]) -> type:
    class SignedReplies(base):
        async def respond(self, data: bytes) -> None:
            if not self.reply:
                raise nats.errors.Error("no reply subject available")
            await publish(self.reply, data, headers=reply_headers(secret, self.subject, self.reply, data))

    return SignedReplies


async def refuse(message: Any, error: str = NOT_SIGNED) -> None:
    if not getattr(message, "reply", None):
        return
    try:
        await message.respond(encode({"ok": False, "error": error}))
    except Exception:
        log.warning("Couldn't refuse an unsigned request on %s", getattr(message, "subject", "?"))


def require(handler: Callable[[Any], Awaitable[None]]) -> Callable[[Any], Awaitable[None]]:
    async def guarded(message: Any) -> None:
        if not accepted(message, MAX_AGE, "request"):
            log.warning("Refused an unsigned request on %s", getattr(message, "subject", "?"))
            await refuse(message)
            return
        await handler(message)

    return guarded
