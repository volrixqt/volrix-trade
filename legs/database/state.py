from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from nats.js.api import KeyValueConfig, StorageType
from nats.js.errors import BucketNotFoundError

from core.messaging.messaging import decode, encode
from core.security.keys import MissingKey, derive

from ..config.nats import HELD_KEEP_DAYS, LEG_EVENT_PREFIX, STATE_BUCKET
from ..nats.publisher import Publisher

log = logging.getLogger("volrix.legs")

PURPOSE = "leg-state"
MARK = b"v1 "
UNSIGNED = "unsigned"
FORGED = "forged"
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Doubt:
    uid: str
    reason: str
    stored_at: datetime | None = None


def state_key() -> bytes | None:
    try:
        return derive(PURPOSE)
    except MissingKey:
        return None


def state_mac(secret: bytes, uid: str, body: bytes) -> bytes:
    digest = hmac.new(secret, b"leg state v1\n" + uid.encode() + b"\n" + body, hashlib.sha256)
    return digest.hexdigest().encode()


def seal(uid: str, snapshot: dict[str, Any], secret: bytes | None = None) -> bytes:
    body = encode(snapshot)
    secret = secret if secret is not None else state_key()
    if secret is None:
        return body
    return MARK + state_mac(secret, uid, body) + b"\n" + body


def unseal(uid: str, value: bytes, secret: bytes | None = None) -> tuple[dict[str, Any] | None, str | None]:
    if not value.startswith(MARK):
        return None, UNSIGNED if decode(value).get("uid") else UNREADABLE
    head, _, body = value[len(MARK) :].partition(b"\n")
    secret = secret if secret is not None else state_key()
    if secret is None or not hmac.compare_digest(state_mac(secret, uid, body), head):
        return None, FORGED
    snapshot = decode(body)
    if snapshot.get("uid") != uid:
        return None, FORGED
    return snapshot, None


class StateStore:
    def __init__(self, publisher: Publisher) -> None:
        self.publisher = publisher
        self.kv = None
        self.doubtful: dict[str, Doubt] = {}

    async def open(self, js) -> bool:
        try:
            self.kv = await js.key_value(STATE_BUCKET)
        except BucketNotFoundError:
            try:
                self.kv = await js.create_key_value(
                    KeyValueConfig(bucket=STATE_BUCKET, history=1, storage=StorageType.FILE)
                )
            except Exception:
                log.warning("Couldn't create the leg state store", exc_info=True)
                return False
        except Exception:
            log.warning("Couldn't open the leg state store", exc_info=True)
            return False
        return True

    async def load(self) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        self.doubtful = {}
        if self.kv is None:
            return found
        secret = state_key()
        watcher = await self.kv.watchall(ignore_deletes=True)
        try:
            async for entry in watcher:
                if entry is None:
                    break
                if not entry.value:
                    continue
                uid = str(entry.key)
                snapshot, doubt = unseal(uid, bytes(entry.value), secret)
                if snapshot is not None:
                    found[uid] = snapshot
                else:
                    created = getattr(entry, "created", None)
                    self.doubtful[uid] = Doubt(uid, doubt, created if isinstance(created, datetime) else None)
        finally:
            await watcher.stop()
        return found

    def expired(self, doubt: Doubt, now: datetime | None = None) -> bool:
        if doubt.stored_at is None:
            return False
        stored_at = doubt.stored_at if doubt.stored_at.tzinfo else doubt.stored_at.replace(tzinfo=UTC)
        return (now or datetime.now(UTC)) - stored_at > timedelta(days=HELD_KEEP_DAYS)

    def save(self, snapshot: dict[str, Any]) -> None:
        uid = snapshot.get("uid")
        if uid:
            self.publisher.raw(f"$KV.{STATE_BUCKET}.{uid}", seal(str(uid), snapshot), None)

    def drop(self, uid: str) -> None:
        self.publisher.raw(f"$KV.{STATE_BUCKET}.{uid}", b"", {"KV-Operation": "PURGE", "Nats-Rollup": "sub"})


class StatefulPublish:
    def __init__(self, publisher: Publisher, state: StateStore) -> None:
        self.publisher = publisher
        self.state = state

    def __call__(self, subject: str, payload: dict[str, Any], msg_id: str | None) -> None:
        if subject.startswith(LEG_EVENT_PREFIX) and isinstance(payload.get("leg"), dict):
            self.state.save(payload["leg"])
        self.publisher(subject, payload, msg_id)
