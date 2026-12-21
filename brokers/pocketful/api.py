from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from ..shared.base import (
    Answer,
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    Session,
    SessionExpired,
    UnreadableAnswer,
    json_or_none,
    safe_message,
    transport_failure,
)
from ..shared.orders import text, to_price

BROKER = "pocketful"
API = "https://algo.pocketful.in"
TIMEOUT = httpx.Timeout(20.0)
DEVICE = "WEB"
ORDER_NUMBERS = 2**31 - 1
FNO_EXCHANGES = frozenset({"NFO", "BFO", "MCX"})
BOOKS = ("pending", "completed")
BOOK_KEY = "volrix_book"
HISTORY_KEY = "order history"


def order_number(client_id: str) -> int:
    digest = hashlib.sha256(client_id.encode()).digest()
    return int.from_bytes(digest[:8], "big") % ORDER_NUMBERS + 1


MARKET_DATA_EXCHANGES = {"NFO": "NSE", "BFO": "BSE"}


def market_segment(exchange: str) -> str:
    return "FutOpt" if exchange in FNO_EXCHANGES else "Capital"


def market_path(exchange: str) -> str:
    return f"/api/v1/marketdata/{MARKET_DATA_EXCHANGES.get(exchange, exchange)}/{market_segment(exchange)}"


def mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def read(body: dict[str, Any]) -> tuple[object, object]:
    return body.get("error_code"), body.get("message")


def answer_of(response: httpx.Response) -> Answer:
    return Answer(BROKER, response, mapping(json_or_none(response)), read)


def data_of(body: dict[str, Any]) -> dict[str, Any]:
    return mapping(body.get("data"))


def rows_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data_of(body).get("orders")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def auth_headers(session: Session | None) -> dict[str, str]:
    headers = {"Accept": "application/json", "x-device-type": DEVICE}
    if session is not None:
        headers["x-authorization-token"] = session.access_token
        headers["Authorization"] = f"Bearer {session.access_token}"
    return headers


async def call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    session: Session | None,
    *,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    envelope: bool = True,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body, _ = await fetch(
        client, method, path, session, params=params, json=json, envelope=envelope, headers=headers
    )
    return body


async def fetch(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    session: Session | None,
    *,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    envelope: bool = True,
    headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await client.request(
            method, API + path, params=params, json=json, headers={**auth_headers(session), **(headers or {})}
        )
    except httpx.TransportError as exc:
        raise transport_failure("Pocketful", exc) from None
    answer = answer_of(response)
    body = answer.body
    if response.is_success and (not envelope or body.get("status") in ("success", True)):
        return body, answer
    reply = answer.reply
    if response.is_success and body.get("status") not in ("error", "failure", False):
        raise UnreadableAnswer("Pocketful sent an answer Volrix couldn't read.", reply=reply)
    message = safe_message(body.get("message"))
    detail = f" ({message})" if message else ""
    if response.status_code == 401:
        raise SessionExpired(f"Your Pocketful session has expired{detail}. Log in again.", reply=reply)
    if response.status_code == 403:
        raise SessionExpired(f"Pocketful refused the session{detail}. Log in again.", reply=reply)
    if response.status_code == 429:
        raise RateLimited(
            message or "Pocketful is rate limiting requests. Wait a few seconds and try again.", reply=reply
        )
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "Pocketful had a problem handling the request. Try again.", body=body, reply=reply
        )
    raise BrokerError(
        message or f"Pocketful rejected the request (HTTP {response.status_code}).", body=body, reply=reply
    )


async def last_price(
    client: httpx.AsyncClient, session: Session, exchange: str, token: str
) -> Decimal | None:
    body = await call(
        client,
        "GET",
        market_path(exchange),
        session,
        params={"token": token, "key": "last_trade_price"},
    )
    return to_price(body.get("data"))


async def order_rows(client: httpx.AsyncClient, credentials: dict[str, str], session: Session) -> list[dict]:
    rows: dict[str, dict[str, Any]] = {}
    for book in BOOKS:
        body = await call(
            client,
            "GET",
            "/api/v1/orders",
            session,
            params={"type": book, "client_id": credentials["client_id"]},
        )
        for row in rows_of(body):
            order_id = text(row.get("oms_order_id"))
            if order_id:
                rows[order_id] = {**row, BOOK_KEY: book}
    return list(rows.values())


async def order_history(
    client: httpx.AsyncClient, credentials: dict[str, str], session: Session, order_id: str
) -> list[dict[str, Any]]:
    body = await call(
        client,
        "GET",
        f"/api/v1/order/{quote(order_id, safe='')}/history",
        session,
        params={"client_id": credentials["client_id"]},
    )
    rows = data_of(body).get(HISTORY_KEY)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


async def cancel(
    client: httpx.AsyncClient,
    credentials: dict[str, str],
    session: Session,
    order_id: str,
    execution_type: str,
) -> None:
    fields = {"client_id": credentials["client_id"], "execution_type": execution_type}
    await call(
        client,
        "DELETE",
        f"/api/v1/orders/{quote(order_id, safe='')}",
        session,
        params=fields,
        json={"oms_order_id": order_id, **fields},
    )
