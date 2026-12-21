from __future__ import annotations

import base64
import json
import os
import secrets
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.messaging.messaging import ACCOUNT_ACCESS, decode, encode
from core.security import signing
from core.security.keys import MissingKey, derive

PURPOSE = "account-access"
UNREADABLE = (
    "The backend's answer for this account couldn't be read: this service needs the backend's "
    "VOLRIX_SERVICE_KEY (docs/security.md), and every service the same version."
)


class SealError(Exception):
    pass


def associated(account_id: Any, nonce: Any) -> bytes:
    return f"volrix access v1|{account_id}|{nonce or ''}".encode()


def seal(reply: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    if not reply.get("ok"):
        return {key: value for key, value in reply.items() if key in ("ok", "error")}
    cipher = AESGCM(derive(PURPOSE))
    iv = os.urandom(12)
    body = json.dumps(reply, separators=(",", ":"), default=str).encode()
    sealed = cipher.encrypt(iv, body, associated(request.get("account_id"), request.get("nonce")))
    return {"ok": True, "sealed": base64.b64encode(iv + sealed).decode()}


def unseal(data: dict[str, Any], account_id: Any, nonce: str) -> dict[str, Any]:
    token = data.get("sealed")
    if not isinstance(token, str):
        raise SealError(UNREADABLE)
    try:
        raw = base64.b64decode(token)
        cipher = AESGCM(derive(PURPOSE))
        body = cipher.decrypt(raw[:12], raw[12:], associated(account_id, nonce))
    except (InvalidTag, ValueError, MissingKey):
        raise SealError(UNREADABLE) from None
    value = json.loads(body)
    if not isinstance(value, dict) or not value.get("ok"):
        raise SealError(UNREADABLE)
    return value


async def fetch(nc: Any, account_id: int, wait: float) -> dict[str, Any]:
    nonce = secrets.token_urlsafe(18)
    try:
        reply = await signing.request(
            nc, ACCOUNT_ACCESS, encode({"account_id": account_id, "nonce": nonce}), wait=wait, what="account"
        )
    except signing.ReplyUnverified:
        return {"ok": False, "error": UNREADABLE}
    data = decode(reply.data)
    if not data.get("ok"):
        return {"ok": False, "error": data.get("error") or "This account isn't available."}
    try:
        return unseal(data, account_id, nonce)
    except SealError as exc:
        return {"ok": False, "error": str(exc)}
