from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote_plus

import httpx

from ..shared.base import (
    Answer,
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    SessionExpired,
    UnreadableAnswer,
    json_or_none,
    safe_message,
    transport_failure,
)
from ..shared.orders import text

BROKER = "delta"
API = (os.environ.get("DELTA_API_URL") or "https://api.india.delta.exchange").rstrip("/")
TIMEOUT = httpx.Timeout(20.0)
USER_AGENT = "volrix-trade"
NAME = "Delta Exchange"

KEY_REVOKED = {"invalid_api_key", "unauthorized", "unauthorizedapiaccess"}
CLOCK = {"expired_signature", "signatureexpired"}
SIGNATURE = {"invalid_signature", "signature mismatch", "signaturemismatch"}
IP_BLOCKED = "ip_not_whitelisted_for_api_key"
CDN_BLOCKED = "forbidden"
MAX_SKEW = 3600.0

MESSAGES = {
    "insufficient_margin": "Not enough margin for this order.",
    "less_than_order_min_size": "The order is smaller than the contract's minimum size.",
    "order_max_size_exceeded": "The order is larger than the contract's maximum size.",
    "immediate_execution_post_only": "A post-only order would have executed immediately.",
    "no_liquidity_for_market_order": "There is no liquidity for a market order right now.",
    "risk_limits_breached": "The order would breach your risk limits.",
    "invalid_contract": "Delta doesn't know this contract (expired or delisted).",
    "trading_blocked": "Trading is blocked for this account or contract.",
    "kyc_pending": "Delta says the account's KYC is pending.",
    "max_orders_count_exceeded": "Too many open orders on this contract.",
    "open_order_not_found": "Delta has no open order with that id: it may have executed or been cancelled.",
    "order_not_found": "Delta has no order with that id.",
    "bad_schema": "Delta didn't accept the request's fields.",
    "min_leverage_exceeded": "The leverage is below the contract's minimum.",
    "max_leverage_exceeded": "The leverage is above the contract's maximum.",
}
LEVERAGE_CODES = {"min_leverage_exceeded", "max_leverage_exceeded"}


def sign(secret: str, method: str, timestamp: str, path: str, query: str, body: str) -> str:
    payload = method + timestamp + path + query + body
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def query_string(params: dict[str, Any] | None) -> str:
    if not params:
        return ""
    return "?" + "&".join(f"{key}={quote_plus(str(value))}" for key, value in params.items())


def encode(payload: Any) -> str:
    return "" if payload is None else json.dumps(payload, separators=(",", ":"))


class ServerClock:
    def __init__(self) -> None:
        self.offset = 0.0

    def now(self) -> float:
        return time.time() + self.offset

    def learn(self, body: Any, sent_at: float) -> bool:
        server = error_context(body).get("server_time")
        try:
            server_time = float(server)
        except (TypeError, ValueError):
            return False
        offset = server_time - sent_at
        if abs(offset) > MAX_SKEW or abs(offset - self.offset) < 1:
            return False
        self.offset = offset
        return True


CLOCK_OFFSET = ServerClock()


def signed_headers(
    credentials: dict[str, str], method: str, path: str, query: str, body: str, now: float | None = None
) -> dict[str, str]:
    timestamp = str(int(CLOCK_OFFSET.now() if now is None else now))
    return {
        "api-key": credentials["api_key"].strip(),
        "timestamp": timestamp,
        "signature": sign(credentials["api_secret"].strip(), method, timestamp, path, query, body),
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def error_code(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, dict):
        return text(error.get("code"))
    return text(error)


def error_context(body: Any) -> dict[str, Any]:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        context = body["error"].get("context")
        if isinstance(context, dict):
            return context
    return {}


def error_message(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    for found in (error.get("message") if isinstance(error, dict) else None, body.get("message")):
        if isinstance(found, str) and found.strip():
            return found
    context = error_context(body)
    return json.dumps(context, separators=(",", ":")) if context else None


def read(body: Any) -> tuple[object, object]:
    return error_code(body), error_message(body)


def describe(code: str | None, body: Any) -> str:
    if code is None:
        return (safe_message(body.get("message")) if isinstance(body, dict) else None) or ""
    plain = MESSAGES.get(code.lower())
    if plain:
        more = text(error_context(body).get("additional_margin_required"))
        if more and code.lower() == "insufficient_margin":
            plain = f"{plain[:-1]}: Delta needs {more} USD more."
        context = error_context(body)
        low, high = text(context.get("min_leverage")), text(context.get("max_leverage"))
        if code.lower() in LEVERAGE_CODES and low and high:
            plain = f"{plain[:-1]}: Delta allows {low}x to {high}x."
        return f"{plain} ({code})"
    return f"Delta rejected the request: {code.replace('_', ' ')}."


def ip_message(body: Any) -> str:
    context = error_context(body)
    seen = text(context.get("client_ip") or context.get("ip"))
    where = f" Delta saw the request from {seen}." if seen else ""
    return (
        "This server's IP isn't whitelisted for the Delta API key (ip_not_whitelisted_for_api_key)."
        f"{where} Add this server's public IP to the key on Delta's API keys page."
    )


def key_of(code: str | None) -> str:
    return " ".join((code or "").split()).lower()


async def call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    *,
    params: dict[str, Any] | None = None,
    payload: Any = None,
    during_login: bool = False,
    whole: bool = False,
) -> Any:
    result, _ = await send(
        client,
        method,
        path,
        credentials,
        params=params,
        payload=payload,
        during_login=during_login,
        whole=whole,
    )
    return result


async def send(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    *,
    params: dict[str, Any] | None = None,
    payload: Any = None,
    during_login: bool = False,
    whole: bool = False,
) -> tuple[Any, Answer]:
    query = query_string(params)
    body = encode(payload)
    for attempt in (1, 2):
        sent_at = time.time()
        headers = signed_headers(credentials, method, path, query, body)
        try:
            response = await client.request(method, API + path + query, headers=headers, content=body or None)
        except httpx.TransportError as exc:
            raise transport_failure(NAME, exc) from None
        found = json_or_none(response)
        if attempt == 1 and response.status_code == 401 and skewed(found, sent_at):
            continue
        return answer(response, found, during_login=during_login, whole=whole)
    raise AssertionError("unreachable")


def skewed(body: Any, sent_at: float) -> bool:
    if key_of(error_code(body)) not in CLOCK:
        return False
    return CLOCK_OFFSET.learn(body, sent_at)


async def public(client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None) -> Any:
    result, _ = await public_send(client, path, params)
    return result


async def public_send(
    client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None
) -> tuple[Any, Answer]:
    try:
        response = await client.get(
            API + path + query_string(params),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
    except httpx.TransportError as exc:
        raise transport_failure(NAME, exc) from None
    return answer(response, json_or_none(response))


def answer(
    response: httpx.Response, body: Any, *, during_login: bool = False, whole: bool = False
) -> tuple[Any, Answer]:
    found = Answer(BROKER, response, body, read)
    if response.is_success and isinstance(body, dict) and body.get("success") is not False:
        return (body if whole else body.get("result")), found
    reply = found.reply
    code = error_code(body)
    key = key_of(code)
    status = response.status_code
    error_body = body if isinstance(body, dict) else None
    if key == IP_BLOCKED:
        raise BrokerError(ip_message(body), body=error_body, reply=reply)
    if key in CLOCK:
        context = error_context(body)
        gap = ""
        try:
            gap = f" by {abs(int(context['server_time']) - int(context['request_time']))} s"
        except (KeyError, TypeError, ValueError):
            pass
        raise BrokerError(
            f"Delta refused the request's timestamp (expired_signature): this server's clock is off{gap}, "
            "more than Delta's 5 seconds. Sync the clock and try again.",
            body=error_body,
            reply=reply,
        )
    if key in SIGNATURE:
        raise BrokerError(
            f"Delta couldn't verify the request signature ({code}). Check the API secret saved for this account.",
            body=error_body,
            reply=reply,
        )
    if status == 401 or key in KEY_REVOKED:
        message = (
            f"Delta refused the API key ({code or 'HTTP 401'}). Check the key and secret, and that the key "
            "is for Delta Exchange India, not Delta Global."
        )
        if during_login:
            raise BrokerError(message, body=error_body, reply=reply)
        raise SessionExpired(message, reply=reply)
    if status == 429:
        raise RateLimited(
            "Delta Exchange is rate limiting requests. Wait a few seconds and try again.", reply=reply
        )
    if status >= 500:
        raise BrokerUnreachable(
            describe(code, body) or "Delta Exchange had a problem handling the request. Try again.",
            body=error_body,
            reply=reply,
        )
    if response.is_success:
        raise UnreadableAnswer(
            "Delta Exchange sent an answer Volrix couldn't read. Try again.", body=error_body, reply=reply
        )
    if status == 403 and (code is None or key == CDN_BLOCKED):
        raise BrokerError(
            "Delta's CDN blocked the request (HTTP 403). Try again; if it persists, check this server's network.",
            body=error_body,
            reply=reply,
        )
    raise BrokerError(
        describe(code, body) or f"Delta rejected the request (HTTP {status}).", body=error_body, reply=reply
    )


def decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")


def micros_or_iso(value: Any) -> datetime | None:
    raw = text(value)
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        if number <= 0:
            return None
        divisor = 1_000_000 if number > 10**14 else 1_000 if number > 10**11 else 1
        return datetime.fromtimestamp(number / divisor, UTC)
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
