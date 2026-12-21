from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from brokers import BROKERS
from brokers.shared.base import BrokerReply

Outcome = Literal["success", "partial", "error"]
OUTCOMES = ("success", "partial", "error")
ENVELOPE_KEYS = ("status", "message", "data", "error")
FAILED_STATES = ("error", "expired")

HTTP_KINDS = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "invalid_request",
    429: "rate_limited",
}


class Envelope[T](BaseModel):
    status: Outcome = "success"
    message: str | None = None
    data: T | None = None
    error: dict[str, Any] | None = None


def is_envelope(payload: Any) -> bool:
    return (
        isinstance(payload, dict)
        and payload.get("status") in OUTCOMES
        and "data" in payload
        and "error" in payload
    )


def unwrap(payload: Any) -> Any:
    return payload["data"] if is_envelope(payload) else payload


def ok[T](data: T, message: str | None = None) -> Envelope[T]:
    return Envelope[Any](status="success", message=message, data=data)


def mixed[T](data: T, failed: int, total: int, what: str = "accounts") -> Envelope[T]:
    if not failed or not total:
        return ok(data)
    if failed == total:
        return Envelope[Any](status="error", message=f"None of the {what} answered.", data=data)
    return Envelope[Any](status="partial", message=f"{failed} of {total} {what} couldn't be read.", data=data)


def per_account[T](items: list[T]) -> Envelope[list[T]]:
    failed = sum(1 for item in items if getattr(item, "state", "ok") in FAILED_STATES)
    return mixed(items, failed, len(items))


def single[T](item: T, state: str, message: str | None, error: dict[str, Any] | None) -> Envelope[T]:
    if state == "ok":
        return ok(item)
    return Envelope[Any](status="error", message=message, data=item, error=error)


def http_kind(status_code: int) -> str:
    return "unavailable" if status_code >= 500 else HTTP_KINDS.get(status_code, "invalid_request")


def error_body(message: str, error: dict[str, Any], **compat: Any) -> dict[str, Any]:
    said = broker_said(error, message)
    if said:
        error = {**error, "said": said}
    return {"status": "error", "message": message, "data": None, "error": error, "detail": message, **compat}


def broker_name(broker: str) -> str:
    client = BROKERS.get(broker)
    return client.spec.name if client is not None else broker


def broker_said(error: Any, ours: str | None = None) -> str | None:
    reply = BrokerReply.from_dict(error.get("broker")) if isinstance(error, dict) else None
    if reply is None:
        return None
    details = ", ".join(
        part for part in (reply.code, f"HTTP {reply.http_status}" if reply.http_status else None) if part
    )
    name = broker_name(reply.broker)
    if reply.message and reply.message.strip() not in (ours or ""):
        return f"{name} said: “{reply.message}”" + (f" ({details})." if details else ".")
    return f"({name}: {details})" if details else None
