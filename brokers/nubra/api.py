from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from ..shared.base import (
    Answer,
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    Session,
    SessionExpired,
    json_or_none,
    safe_message,
    transport_failure,
)
from ..shared.orders import text, to_price

API = "https://api.nubra.io"
TIMEOUT = httpx.Timeout(20.0)
SESSION_STATUSES = {401, 440}
DEVICE_PREFIX = "volrix-"


def phone_number(value: str | None) -> str:
    return "".join((value or "").split())


def device_id(credentials: dict[str, str], session: Session | None = None) -> str:
    saved = session.extra.get("device_id") if session is not None else None
    if saved:
        return saved
    digest = hashlib.sha256(f"nubra:{phone_number(credentials.get('phone'))}".encode()).hexdigest()
    return DEVICE_PREFIX + digest[:20]


def headers(credentials: dict[str, str], session: Session) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Authorization": f"Bearer {session.access_token}",
        "x-device-id": device_id(credentials, session),
    }


def paise(value: Decimal | None) -> int:
    return int(((value or Decimal(0)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rupees(value: Any) -> Decimal | None:
    amount = to_price(value)
    return (amount / 100).normalize() if amount is not None else None


def iso_time(value: Any) -> datetime | None:
    raw = text(value)
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def error_field(body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    return body.get("error") if safe_message(body.get("error")) else body.get("message")


def error_text(body: Any) -> str | None:
    return safe_message(error_field(body))


def error_code(body: Any) -> Any:
    return body.get("nubra_error_code") if isinstance(body, dict) else None


def read(body: Any) -> tuple[Any, Any]:
    return error_code(body), error_field(body)


def answer_of(response: httpx.Response) -> Answer:
    return Answer("nubra", response, json_or_none(response), read)


async def send(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    session: Session,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    try:
        response = await client.request(
            method, f"{API}/{path.lstrip('/')}", headers=headers(credentials, session), **kwargs
        )
    except httpx.TransportError as exc:
        raise transport_failure("Nubra", exc) from None
    answer = answer_of(response)
    body = answer.body
    if response.is_success:
        return body, answer
    message = error_text(body)
    if response.status_code in SESSION_STATUSES:
        raise SessionExpired(
            "Your Nubra session has expired or another login replaced it. Log in again."
            + (f" Nubra said: {message}" if message else ""),
            reply=answer.reply,
        )
    if response.status_code == 429:
        raise RateLimited(
            "Nubra is rate limiting requests. Wait a few seconds and try again.", reply=answer.reply
        )
    error_body = body if isinstance(body, dict) else None
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "Nubra had a problem handling the request. Try again.",
            body=error_body,
            reply=answer.reply,
        )
    raise BrokerError(
        message or f"Nubra rejected the request (HTTP {response.status_code}).",
        body=error_body,
        reply=answer.reply,
    )


async def call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    session: Session,
    **kwargs: Any,
) -> Any:
    body, _ = await send(client, method, path, credentials, session, **kwargs)
    return body
