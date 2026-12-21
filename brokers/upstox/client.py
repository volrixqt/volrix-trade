import asyncio
import os
import re
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from core.catalog.instruments import INSTRUMENTS_FILE, current_dir, symbols_file

from ..network.http import http_client
from ..network.route import Route
from ..shared.base import (
    Answer,
    BrokerError,
    BrokerSpec,
    BrokerUnreachable,
    CredentialField,
    OrderResult,
    OrderState,
    PermissionDenied,
    RateLimited,
    Session,
    SessionExpired,
    TestOrderRequest,
    UnreadableAnswer,
    json_or_none,
    next_ist,
    safe_message,
    totp_now,
    transport_failure,
)
from ..shared.funds import ALL, Funds, FundsRow, amount, dig, section, total
from ..shared.history import (
    HistoryItem,
    NoHistoryAccess,
    Row,
    borrowed,
    chunk_days,
    history_client,
    ordered,
    pace,
    spans,
    wants_oi,
)
from ..shared.quotes import Pacer, QuoteItem, paced_prices, positive
from . import history

API = "https://api.upstox.com"
HFT = "https://api-hft.upstox.com"
TIMEOUT = httpx.Timeout(20.0)

TOKEN_ERRORS = {"UDAPI100050"}
RATE_ERRORS = {"UDAPI10005"}
STATIC_IP_ERROR = "UDAPI1154"
NOT_FOUND = "UDAPI100010"
FUNDS_CLOSED = "UDAPI100072"

LOGIN_MESSAGES = {
    "UDAPI100068": (
        "Upstox didn't accept the API key or the redirect URL. Check the API key, and that the app's "
        "Redirect URL is exactly the one shown on the account page."
    ),
    "UDAPI100069": "Upstox didn't accept the API key and secret. Check both in the account settings.",
    "UDAPI100070": (
        "Upstox didn't accept the redirect URL. Set the app's Redirect URL to exactly the one shown on "
        "the account page."
    ),
    "UDAPI100057": "Upstox didn't accept the login code (each code works once). Log in again.",
    "UDAPI100058": (
        "Your Upstox account has no active segments. Reactivate them in the Upstox app or website, "
        "then log in again."
    ),
    "UDAPI1241": "Upstox needs the 6-digit PIN. Edit the account and enter it again.",
    "UDAPI1242": "Upstox didn't accept the TOTP code. Check the TOTP key in the account settings.",
    "UDAPI100096": "Upstox didn't accept the API key. Check it in the account settings.",
    "UDAPI100097": "Upstox didn't accept the PIN or the TOTP code. Check the PIN and the TOTP key.",
    "UDAPI100098": "Enable TOTP for your Upstox account first, then try automatic login again.",
    "UDAPI100099": (
        "Upstox allows only a few TOTP logins (1 a second, 10 a minute, 60 in 30 minutes). "
        "Wait a few minutes and try again."
    ),
    "UDAPI100101": "Upstox allows TOTP login only for individual apps. Log in manually instead.",
}

FINAL_STATES: dict[str, OrderState] = {
    "complete": "filled",
    "cancelled": "cancelled",
    "cancelled after market order": "cancelled",
    "rejected": "rejected",
}

CASH_SEGMENTS = {"NSE": "NSE_EQ", "BSE": "BSE_EQ"}


class Upstox:
    spec = BrokerSpec(
        id="upstox",
        name="Upstox",
        fields=(
            CredentialField(
                "api_key", "API key", "app", secret=False, help="From your app on the Upstox developer site."
            ),
            CredentialField("api_secret", "API secret", "app", help="Shown with the API key in My Apps."),
            CredentialField("pin", "PIN", "auto_login", help="Your 6-digit Upstox login PIN."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled TOTP for your Upstox account (not the 6-digit code).",
            ),
        ),
        console_url="https://account.upstox.com/developer/apps",
        console_help=(
            "Create an app in My Apps on the Upstox developer site to get the API key and secret. Register "
            "this server's public IP under Static IPs (one primary and one secondary per user): Upstox "
            "rejects orders from any other address. The IPs can be changed once a week, and a change "
            "ends the current session."
        ),
        redirect_help="Set this as the Redirect URL of your Upstox app. It must match exactly.",
        auto_login_help=(
            "Volrix logs in with your PIN and a TOTP code, using Upstox's documented TOTP login API. "
            "Enable TOTP for your Upstox account first. Each login ends the app's previous session."
        ),
        default_test_symbol="IDEA",
    )

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        data_dir: Path | str | None = None,
        route: Route | None = None,
    ):
        self._transport = transport
        self.route = route
        self._data_dir = data_dir
        self._keys: dict[tuple[str, str, str], str] = {}

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return f"{API}/v2/login/authorization/dialog?" + urlencode(
            {
                "client_id": credentials["api_key"],
                "redirect_uri": redirect_url,
                "response_type": "code",
                "state": state,
            }
        )

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        code = params.get("code")
        if not code:
            raise BrokerError("Upstox login was cancelled or didn't finish. Try logging in again.")
        if not redirect_url:
            raise BrokerError("The Upstox login is missing its redirect URL. Start the login again.")
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                f"{API}/v2/login/authorization/token",
                data={
                    "code": code,
                    "client_id": credentials["api_key"],
                    "client_secret": credentials["api_secret"],
                    "redirect_uri": redirect_url,
                    "grant_type": "authorization_code",
                },
                during_login=True,
            )
        return _session(data, answer)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        pin = credentials.get("pin", "").strip()
        if not re.fullmatch(r"\d{6}", pin):
            raise BrokerError("The Upstox PIN is 6 digits. Edit the account and enter it again.")
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                f"{API}/v2/totp-login/authorization/token",
                headers={"Content-Type": "application/json", "x-api-key": credentials["api_key"]},
                json={"totp": totp_now(credentials["totp_secret"]), "pin": pin},
                during_login=True,
            )
        return _session(data, answer)

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            data = await _call(client, "GET", f"{API}/v2/user/profile", session=session)
        data = data if isinstance(data, dict) else {}
        return {"client_id": data.get("user_id"), "user_name": data.get("user_name")}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            try:
                data = await _call(
                    client,
                    "GET",
                    f"{API}/v3/user/get-funds-and-margin",
                    session=session,
                    headers={"Api-Version": "3.0"},
                )
            except BrokerError as exc:
                if error_code(exc.body) == FUNDS_CLOSED:
                    raise BrokerError(
                        "Upstox's funds service is closed from midnight to 5:30 AM IST. Try again after 5:30 AM.",
                        reply=exc.reply,
                    ) from None
                raise
        ready = section(dig(data, "available_to_trade"))
        cash, pledge = (
            section(ready.get("cash_available_to_trade")),
            section(ready.get("pledge_available_to_trade")),
        )
        return Funds(
            (
                FundsRow(
                    ALL,
                    available_margin=amount(ready.get("total")),
                    used_margin=total(dig(cash, "margin_used", "total"), dig(pledge, "margin_used", "total")),
                    cash=amount(cash.get("total")),
                    collateral=amount(dig(pledge, "margin_from_pledge", "total")),
                ),
            )
        )

    def history_http(self) -> httpx.AsyncClient:
        return history_client(self._transport, self.route)

    async def candles(
        self,
        credentials: dict[str, str],
        session: Session,
        item: HistoryItem,
        start: date,
        end: date,
        *,
        oi: bool = True,
        pacer: Pacer | None = None,
        http: httpx.AsyncClient | None = None,
        until: datetime | None = None,
        daily: bool = False,
    ) -> list[Row]:
        oi = wants_oi(item, oi)
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            for first, last in spans(start, end, chunk_days("upstox", daily)):
                for url in history.requests(item, first, last, daily=daily):
                    await pace(pacer)
                    try:
                        data = await _call(client, "GET", url, session=session)
                    except _PermissionDenied as exc:
                        raise NoHistoryAccess(
                            "This Upstox app has no access to historical candles.", reply=exc.reply
                        ) from None
                    rows.extend(history.parse(data, oi))
        return ordered(rows, start, end, until)

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices("upstox", items, lambda chunk: self._ltp(session, chunk), pacer)

    async def _ltp(self, session: Session, items) -> dict[str, Decimal]:
        wanted = {item.broker_token: item.key for item in items if item.broker_token}
        if not wanted:
            return {}
        async with self._client() as client:
            try:
                data = await _call(
                    client,
                    "GET",
                    f"{API}/v3/market-quote/ltp",
                    session=session,
                    params={"instrument_key": ",".join(wanted)},
                )
            except _PermissionDenied as exc:
                raise PermissionDenied(
                    "This Upstox app has no access to market quotes.", reply=exc.reply
                ) from None
        prices = {}
        for row in data.values() if isinstance(data, dict) else []:
            if not isinstance(row, dict):
                continue
            key = wanted.get(str(row.get("instrument_token") or ""))
            price = positive(row.get("last_price"))
            if key is not None and price is not None:
                prices[key] = price
        return prices

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        key = await self.instrument_key(exchange, symbol)
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client,
                    "GET",
                    f"{API}/v3/market-quote/ltp",
                    session=session,
                    params={"instrument_key": key},
                )
            except _PermissionDenied:
                return None
        rows = [row for row in data.values() if isinstance(row, dict)] if isinstance(data, dict) else []
        row = next((r for r in rows if r.get("instrument_token") == key), rows[0] if len(rows) == 1 else None)
        price = row.get("last_price") if row else None
        if price in (None, ""):
            raise BrokerError(f"Upstox has no last price for {symbol} on {exchange}.", reply=answer.reply)
        return Decimal(str(price))

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        key = await self.instrument_key(order.exchange, order.symbol)
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                f"{HFT}/v3/order/place",
                session=session,
                json={
                    "quantity": order.quantity,
                    "product": "D",
                    "validity": "DAY",
                    "price": float(order.price),
                    "tag": order.tag,
                    "instrument_token": key,
                    "order_type": "LIMIT",
                    "transaction_type": "BUY",
                    "disclosed_quantity": 0,
                    "trigger_price": 0,
                    "is_amo": order.after_market,
                    "slice": False,
                },
            )
        ids = data.get("order_ids") if isinstance(data, dict) else None
        order_id = str(ids[0]) if isinstance(ids, list) and ids and ids[0] else ""
        if not order_id:
            raise BrokerError(
                "Upstox accepted the request but returned no order ID. Check your Upstox order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            try:
                row = await _call(
                    client, "GET", f"{API}/v2/order/details", session=session, params={"order_id": order_id}
                )
            except BrokerError as exc:
                if isinstance(exc, SessionExpired) or error_code(exc.body) != NOT_FOUND:
                    raise
                row = None
        if not isinstance(row, dict) or not row:
            return OrderResult(order_id, "pending", "SUBMITTED")
        status = " ".join(str(row.get("status") or "").split()).lower()
        return OrderResult(
            order_id=order_id,
            state=FINAL_STATES.get(status, "pending" if status else "unknown"),
            broker_status=status.upper()[:64] or None,
            exchange_order_id=str(row.get("exchange_order_id") or "") or None,
            message=safe_message(row.get("status_message")) or safe_message(row.get("status_message_raw")),
        )

    async def cancel_order(
        self,
        credentials: dict[str, str],
        session: Session,
        order_id: str,
        *,
        after_market: bool,
        exchange_order_id: str | None = None,
    ) -> OrderResult:
        async with self._client() as client:
            await _call(
                client, "DELETE", f"{HFT}/v3/order/cancel", session=session, params={"order_id": order_id}
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def instrument_key(self, exchange: str, symbol: str) -> str:
        return await asyncio.to_thread(self._instrument_key, exchange.upper(), symbol.upper())

    def _instrument_key(self, exchange: str, symbol: str) -> str:
        folder = current_dir(self._data_dir or os.environ.get("DATA_DIR", "data"))
        path = folder / symbols_file("upstox") if folder else None
        if path is None or not path.is_file():
            raise BrokerError(
                "Upstox's instrument list isn't downloaded yet. Refresh the instrument lists on the "
                "Instruments page, then try again."
            )
        cached = self._keys.get((folder.name, exchange, symbol))
        if cached:
            return cached
        segment = CASH_SEGMENTS.get(exchange, f"{exchange}_EQ")
        import duckdb

        con = duckdb.connect()
        try:
            row = con.execute(
                """
                SELECT s.token FROM read_parquet(?) s JOIN read_parquet(?) i USING (key)
                WHERE i.segment = ? AND upper(s.symbol) = ?
                ORDER BY i.series = 'EQ' DESC, s.key LIMIT 1
                """,
                [str(path), str(folder / INSTRUMENTS_FILE), segment, symbol],
            ).fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            raise BrokerError(f"Upstox's instrument list has no {symbol} on {exchange}.")
        self._keys[(folder.name, exchange, symbol)] = str(row[0])
        return str(row[0])


class _PermissionDenied(PermissionDenied):
    pass


def _session(data: Any, answer: Answer) -> Session:
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise BrokerError("Upstox didn't return an access token. Try logging in again.", reply=answer.reply)
    return Session(
        access_token=token.strip(),
        expires_at=next_ist(time(3, 30), now=datetime.now(UTC)),
        client_id=data.get("user_id") or None,
        user_name=data.get("user_name") or None,
    )


def first_error(body: Any) -> dict[str, Any]:
    errors = body.get("errors") if isinstance(body, dict) else None
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        return errors[0]
    return {}


def error_code(body: Any) -> str:
    return str(_raw_code(body) or "").upper()


def _raw_code(body: Any) -> Any:
    error = first_error(body)
    return error.get("error_code") or error.get("errorCode")


def _read(body: Any) -> tuple[object, object]:
    message = first_error(body).get("message") or (body.get("message") if isinstance(body, dict) else None)
    return _raw_code(body), message


async def _call(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> Any:
    return (await _answer(client, method, url, **kwargs))[0]


async def _answer(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    session: Session | None = None,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    sent = {"Accept": "application/json", **(headers or {})}
    if session:
        sent["Authorization"] = f"Bearer {session.access_token}"
    try:
        response = await client.request(method, url, headers=sent, **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("Upstox", exc) from None
    body = json_or_none(response)
    answer = Answer("upstox", response, body, _read)
    if response.is_success:
        if isinstance(body, list):
            return body, answer
        if isinstance(body, dict) and body.get("status") != "error":
            return body.get("data") if body.get("status") == "success" else body, answer

    body = body if isinstance(body, dict) else {}
    code = error_code(body)
    message = safe_message(first_error(body).get("message")) or safe_message(body.get("message"))
    if response.is_success and body.get("status") != "error":
        raise UnreadableAnswer("Upstox sent an answer Volrix couldn't read.", reply=answer.reply)
    if not during_login and (code in TOKEN_ERRORS or response.status_code == 401):
        raise SessionExpired("Your Upstox session has expired. Log in again.", reply=answer.reply)
    if during_login and code in LOGIN_MESSAGES:
        raise BrokerError(LOGIN_MESSAGES[code], body=body, reply=answer.reply)
    if code == STATIC_IP_ERROR:
        raise BrokerError(
            (message or "Access to this API is blocked due to static IP restrictions.")
            + " Register this server's public IP under Static IPs in Upstox My Apps.",
            body=body,
            reply=answer.reply,
        )
    if response.status_code == 429 or code in RATE_ERRORS:
        raise RateLimited(
            "Upstox is rate limiting requests. Wait a few seconds and try again.", reply=answer.reply
        )
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "Upstox had a problem handling the request. Try again.", body=body, reply=answer.reply
        )
    if response.status_code == 403:
        raise _PermissionDenied(
            message or "Your Upstox app doesn't have permission for this.", body=body, reply=answer.reply
        )
    raise BrokerError(
        message or f"Upstox rejected the request (HTTP {response.status_code}).",
        body=body,
        reply=answer.reply,
    )
