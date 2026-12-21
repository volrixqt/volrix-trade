from __future__ import annotations

import json
from datetime import datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..shared.base import (
    Answer,
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    Session,
    SessionExpired,
    json_or_none,
    next_ist,
    safe_message,
    transport_failure,
)
from ..shared.orders import text

LOGIN_HOST = "https://mis.kotaksecurities.com"
TIMEOUT = httpx.Timeout(20.0)
FIN_KEY = "neotradeapi"
ORDER_SOURCE = "NEOTRADEAPI"
SESSION_STATUSES = {401, 403}
SESSION_CODES = {1003}
IP_CODES = {1037, 100008}
SESSION_ENDS = time(0, 0)
HOST_SUFFIX = ".kotaksecurities.com"
NO_DATA = {"no data", "no data found"}

IP_HINT = (
    " Kotak Neo only takes orders from the static IP registered for the account, and the session must be "
    "created from that IP: register this server's public IP in the Neo app (Trade API), then log in again."
)


def phone_number(value: str | None) -> str:
    digits = "".join((value or "").split())
    return digits[3:] if digits.startswith("+91") and len(digits) == 13 else digits


def base_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    parts = urlsplit(value.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host.endswith(HOST_SUFFIX):
        return None
    return f"https://{host}" + (f":{parts.port}" if parts.port else "")


def session_base(session: Session) -> str:
    base = base_url(session.extra.get("base_url"))
    if not base or not session.extra.get("sid"):
        raise SessionExpired("This Kotak Neo session is missing its server details. Log in again.")
    return base


def session_expiry(now: datetime) -> datetime:
    return next_ist(SESSION_ENDS, now=now)


def headers(credentials: dict[str, str], session: Session) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Authorization": (credentials.get("access_token") or "").strip(),
        "Auth": session.access_token,
        "Sid": session.extra.get("sid", ""),
        "neo-fin-key": FIN_KEY,
    }


def quote_headers(credentials: dict[str, str]) -> dict[str, str]:
    return {"Accept": "application/json", "Authorization": (credentials.get("access_token") or "").strip()}


def jdata(body: dict[str, Any]) -> dict[str, str]:
    return {"jData": json.dumps(body, separators=(",", ":"))}


def decimal_text(value: Decimal | None) -> str:
    if value is None:
        return "0"
    return format(value.normalize(), "f")


def first_error(body: Any) -> dict[str, Any]:
    errors = body.get("error") if isinstance(body, dict) else None
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        return errors[0]
    return {}


def error_field(body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    for key in ("emsg", "errMsg", "message"):
        if safe_message(body.get(key)):
            return body[key]
    errors = body.get("error")
    return first_error(body).get("message") if isinstance(errors, list) else errors


def error_text(body: Any) -> str | None:
    return safe_message(error_field(body))


def error_code(body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    for key in ("stCode", "errCode", "errorCode"):
        if body.get(key) not in (None, ""):
            return body[key]
    return first_error(body).get("code")


def read(body: Any) -> tuple[Any, Any]:
    return error_code(body), error_field(body)


def answer_of(response: httpx.Response) -> Answer:
    return Answer("kotak", response, json_or_none(response), read)


def code(body: Any) -> int | None:
    if not isinstance(body, dict) or body.get("stCode") is None:
        return None
    try:
        return int(str(body.get("stCode")).strip())
    except ValueError:
        return None


def failed(body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    stat = text(body.get("stat"))
    status_code = code(body)
    return (stat is not None and stat.lower() != "ok") or (status_code is not None and status_code != 200)


def check(answer: Answer) -> Any:
    response, body = answer.response, answer.body
    message = error_text(body)
    said = f" Kotak Neo said: {message}" if message else ""
    status_code = code(body)
    error_body = body if isinstance(body, dict) else None
    if status_code in IP_CODES:
        raise BrokerError(
            (message or "Kotak Neo refused the request from this IP.") + IP_HINT,
            status=403,
            body=error_body,
            reply=answer.reply,
        )
    if status_code in SESSION_CODES or response.status_code in SESSION_STATUSES:
        raise SessionExpired(
            "Your Kotak Neo session has expired or was replaced. Log in again." + said, reply=answer.reply
        )
    if response.status_code == 429:
        raise RateLimited(
            "Kotak Neo is rate limiting requests. Wait a few seconds and try again.", reply=answer.reply
        )
    if response.status_code >= 500 or response.status_code == 424:
        raise BrokerUnreachable(
            message or "Kotak Neo had a problem handling the request. Try again.",
            body=error_body,
            reply=answer.reply,
        )
    if not response.is_success:
        raise BrokerError(
            message or f"Kotak Neo rejected the request (HTTP {response.status_code}).",
            body=error_body,
            reply=answer.reply,
        )
    if failed(body):
        raise BrokerError(message or "Kotak Neo rejected the request.", body=error_body, reply=answer.reply)
    return body


async def send(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    session: Session,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    url = f"{session_base(session)}/{path.lstrip('/')}"
    try:
        response = await client.request(method, url, headers=headers(credentials, session), **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("Kotak Neo", exc) from None
    answer = answer_of(response)
    return check(answer), answer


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


def no_data(exc: BrokerError) -> bool:
    message = error_text(exc.body) or exc.message
    return (message or "").strip().rstrip(".").lower() in NO_DATA


async def listing(client: httpx.AsyncClient, path: str, credentials: dict[str, str], session: Session) -> Any:
    try:
        return await call(client, "GET", path, credentials, session)
    except (SessionExpired, RateLimited, BrokerUnreachable):
        raise
    except BrokerError as exc:
        if no_data(exc):
            return {"data": []}
        raise


async def quotes(
    client: httpx.AsyncClient, credentials: dict[str, str], session: Session, queries: list[str], kind: str
) -> list[dict[str, Any]]:
    url = f"{session_base(session)}/script-details/1.0/quotes/neosymbol/{','.join(queries)}/{kind}"
    try:
        response = await client.get(url, headers=quote_headers(credentials))
    except httpx.TransportError as exc:
        raise transport_failure("Kotak Neo", exc) from None
    body = check(answer_of(response))
    if isinstance(body, dict):
        body = body.get("data")
    return [row for row in body if isinstance(row, dict)] if isinstance(body, list) else []
