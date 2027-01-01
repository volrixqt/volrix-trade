import re
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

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
from ..shared.funds import ALL, Funds, FundsRow, amount, section
from ..shared.history import (
    HistoryItem,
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

API = "https://apiconnect.angelone.in"
PUBLISHER_LOGIN = "https://smartapi.angelone.in/publisher-login"
TIMEOUT = httpx.Timeout(20.0)

CLIENT_HEADERS = {
    "Accept": "application/json",
    "X-UserType": "USER",
    "X-SourceID": "WEB",
    "X-ClientLocalIP": "127.0.0.1",
    "X-ClientPublicIP": "106.193.147.98",
    "X-MACAddress": ":".join(re.findall("..", f"{uuid.getnode():012x}")),
}

TOKEN_ERRORS = {"AG8001", "AG8002", "AG8003", "AB1010", "AB1011"}
RATE_MESSAGES = ("too many requests", "exceeding access rate")

FINAL_STATES: dict[str, OrderState] = {
    "complete": "filled",
    "cancelled": "cancelled",
    "rejected": "rejected",
}


class AngelOne:
    spec = BrokerSpec(
        id="angelone",
        name="Angel One",
        fields=(
            CredentialField(
                "api_key",
                "API key",
                "app",
                help="From your app on the SmartAPI site (My Apps).",
            ),
            CredentialField(
                "client_code",
                "Client ID",
                "auto_login",
                secret=False,
                placeholder="A123456",
                help="The client ID you log in to Angel One with.",
            ),
            CredentialField("pin", "PIN", "auto_login", help="Your 4-digit Angel One login PIN (MPIN)."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled TOTP on the SmartAPI site (not the 6-digit code).",
            ),
        ),
        console_url="https://smartapi.angelone.in/signup",
        console_help=(
            "Create an app on the SmartAPI site to get the API key. Register this server's public IP "
            "as the app's static IP: Angel One rejects orders from any other address."
        ),
        redirect_help="Set this as the Redirect URL of your SmartAPI app.",
        auto_login_help=(
            "Volrix logs in with your client ID, PIN and a TOTP code, using SmartAPI's documented "
            "login API. Enable TOTP for your account on the SmartAPI site first."
        ),
        default_test_symbol="IDEA",
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._scrips: dict[tuple[str, str], tuple[str, str]] = {}

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT, base_url=API)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return f"{PUBLISHER_LOGIN}?" + urlencode(
            {"api_key": credentials["api_key"], "redirect_url": redirect_url, "state": state}
        )

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        token = params.get("auth_token")
        if not token:
            raise BrokerError("Angel One login was cancelled or didn't finish. Try logging in again.")
        return await self._session(credentials, token, params.get("feed_token"))

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                "/rest/auth/angelbroking/user/v1/loginByPassword",
                credentials,
                json={
                    "clientcode": credentials["client_code"],
                    "password": credentials["pin"],
                    "totp": totp_now(credentials["totp_secret"]),
                },
                during_login=True,
            )
        token = data.get("jwtToken") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise BrokerError(
                "Angel One didn't return a session. Check the client ID, PIN and TOTP key.",
                reply=answer.reply,
            )
        return await self._session(credentials, token, data.get("feedToken"))

    async def _session(self, credentials: dict[str, str], token: str, feed_token: Any = None) -> Session:
        token = token.removeprefix("Bearer ").strip()
        extra = (
            {"feed_token": feed_token.strip()} if isinstance(feed_token, str) and feed_token.strip() else {}
        )
        session = Session(access_token=token, expires_at=next_ist(time(0, 0), now=datetime.now(UTC)))
        try:
            profile = await self.verify(credentials, session)
        except SessionExpired as exc:
            raise BrokerError(
                "Angel One didn't accept the login. Try logging in again.", reply=exc.reply
            ) from None
        except BrokerError:
            return Session(token, session.expires_at, credentials.get("client_code"), extra=extra)
        return Session(
            token,
            session.expires_at,
            profile.get("client_id") or credentials.get("client_code"),
            profile.get("user_name"),
            extra,
        )

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            data = await _call(
                client, "GET", "/rest/secure/angelbroking/user/v1/getProfile", credentials, session
            )
        data = data if isinstance(data, dict) else {}
        return {"client_id": data.get("clientcode"), "user_name": data.get("name")}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            data = await _call(
                client, "GET", "/rest/secure/angelbroking/user/v1/getRMS", credentials, session
            )
        data = section(data)
        tradeable = amount(data.get("availablecash"))
        used = amount(data.get("utiliseddebits"))
        payout = amount(data.get("utilisedpayout"))
        cash = collateral = None
        if tradeable is not None and payout is not None:
            collateral = tradeable - payout
            cash = payout + (used or 0)
        return Funds(
            (FundsRow(ALL, available_margin=tradeable, used_margin=used, cash=cash, collateral=collateral),)
        )

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        trading_symbol, token = await self._scrip(credentials, session, exchange, symbol)
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                "/rest/secure/angelbroking/order/v1/getLtpData",
                credentials,
                session,
                json={"exchange": exchange, "tradingsymbol": trading_symbol, "symboltoken": token},
            )
        price = data.get("ltp") if isinstance(data, dict) else None
        if price in (None, ""):
            raise BrokerError(f"Angel One has no last price for {symbol} on {exchange}.", reply=answer.reply)
        return Decimal(str(price))

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices(
            "angelone", items, lambda chunk: self._quotes(credentials, session, chunk), pacer
        )

    async def _quotes(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        wanted: dict[tuple[str, str], str] = {}
        tokens: dict[str, list[str]] = {}
        for item in items:
            if item.exchange and item.broker_token:
                wanted[(item.exchange, item.broker_token)] = item.key
                tokens.setdefault(item.exchange, []).append(item.broker_token)
        if not tokens:
            return {}
        async with self._client() as client:
            data = await _call(
                client,
                "POST",
                "/rest/secure/angelbroking/market/v1/quote/",
                credentials,
                session,
                json={"mode": "LTP", "exchangeTokens": tokens},
            )
        rows = data.get("fetched") if isinstance(data, dict) else None
        prices = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            key = wanted.get((str(row.get("exchange") or ""), str(row.get("symbolToken") or "")))
            price = positive(row.get("ltp"))
            if key is not None and price is not None:
                prices[key] = price
        return prices

    def history_http(self) -> httpx.AsyncClient:
        return history_client(self._transport, self.route, base_url=API)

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
            for first, last in spans(start, end, chunk_days("angelone", daily)):
                payload = history.payload(item, first, last, until if last == end else None, daily)
                await pace(pacer)
                data = await _call(client, "POST", API + history.CANDLES, credentials, session, json=payload)
                found = history.parse(data, item)
                if found and oi and not daily:
                    await pace(pacer)
                    data = await _call(
                        client, "POST", API + history.OPEN_INTEREST, credentials, session, json=payload
                    )
                    found = history.with_oi(found, history.parse_oi(data, item))
                rows.extend(found)
        return ordered(rows, start, end, until)

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        trading_symbol, token = await self._scrip(credentials, session, order.exchange, order.symbol)
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                "/rest/secure/angelbroking/order/v1/placeOrder",
                credentials,
                session,
                json={
                    "variety": "NORMAL",
                    "tradingsymbol": trading_symbol,
                    "symboltoken": token,
                    "transactiontype": "BUY",
                    "exchange": order.exchange,
                    "ordertype": "LIMIT",
                    "producttype": "DELIVERY",
                    "duration": "DAY",
                    "price": str(order.price),
                    "squareoff": "0",
                    "stoploss": "0",
                    "quantity": str(order.quantity),
                    "ordertag": order.tag,
                },
            )
        order_id = str((data.get("orderid") if isinstance(data, dict) else None) or "")
        if not order_id:
            raise BrokerError(
                "Angel One accepted the request but returned no order ID. Check your Angel One order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            rows = await _call(
                client, "GET", "/rest/secure/angelbroking/order/v1/getOrderBook", credentials, session
            )
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and str(row.get("orderid")) == order_id:
                status = str(row.get("orderstatus") or row.get("status") or "").strip().lower()
                return OrderResult(
                    order_id=order_id,
                    state=FINAL_STATES.get(status, "pending" if status else "unknown"),
                    broker_status=status.upper()[:64] or None,
                    exchange_order_id=str(row.get("exchangeorderid") or "") or None,
                    message=safe_message(row.get("text")),
                )
        return OrderResult(order_id, "pending", "SUBMITTED")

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
                client,
                "POST",
                "/rest/secure/angelbroking/order/v1/cancelOrder",
                credentials,
                session,
                json={"variety": "NORMAL", "orderid": order_id},
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def _scrip(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> tuple[str, str]:
        key = (exchange, symbol)
        if key in self._scrips:
            return self._scrips[key]
        wanted = f"{symbol}-EQ" if exchange == "NSE" else symbol
        async with self._client() as client:
            rows, answer = await _answer(
                client,
                "POST",
                "/rest/secure/angelbroking/order/v1/searchScrip",
                credentials,
                session,
                json={"exchange": exchange, "searchscrip": symbol},
            )
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("tradingsymbol") == wanted and row.get("symboltoken"):
                self._scrips[key] = (wanted, str(row["symboltoken"]))
                return self._scrips[key]
        raise BrokerError(f"Angel One doesn't know the symbol {symbol} on {exchange}.", reply=answer.reply)


async def _call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    session: Session | None = None,
    *,
    during_login: bool = False,
    **kwargs: Any,
) -> Any:
    data, _ = await _answer(client, method, path, credentials, session, during_login=during_login, **kwargs)
    return data


async def _answer(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    credentials: dict[str, str],
    session: Session | None = None,
    *,
    during_login: bool = False,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    headers = {**CLIENT_HEADERS, "X-PrivateKey": credentials["api_key"]}
    if method == "POST":
        headers["Content-Type"] = "application/json"
    if session:
        headers["Authorization"] = f"Bearer {session.access_token}"
    try:
        response = await client.request(method, path, headers=headers, **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("Angel One", exc) from None
    parsed = json_or_none(response)
    answer = Answer("angelone", response, parsed, _read)
    body = parsed if isinstance(parsed, dict) else {}
    if response.is_success and body.get("status") in (True, "true"):
        return body.get("data"), answer
    raw_code = _code(body)
    refused = isinstance(parsed, dict) and (body.get("status") in (False, "false") or bool(raw_code))
    if response.is_success and not refused:
        raise UnreadableAnswer("Angel One sent an answer Volrix couldn't read.", reply=answer.reply)

    message = safe_message(body.get("message"))
    code = str(raw_code or "").upper()
    if not during_login and (code in TOKEN_ERRORS or response.status_code == 401):
        raise SessionExpired("Your Angel One session has expired. Log in again.", reply=answer.reply)
    if _rate_limited(response.status_code, code, message):
        raise RateLimited(
            message
            or "Angel One refused the request, usually its rate limit. Wait a few seconds and try again.",
            reply=answer.reply,
        )
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "Angel One had a problem handling the request. Try again.",
            body=body,
            reply=answer.reply,
        )
    raise BrokerError(
        message or f"Angel One rejected the request (HTTP {response.status_code}).",
        body=body,
        reply=answer.reply,
    )


def _rate_limited(status: int, code: str, message: str | None) -> bool:
    if status >= 500:
        return False
    if status == 429 or (status == 403 and not code):
        return True
    said = (message or "").lower()
    return any(text in said for text in RATE_MESSAGES)


def _code(body: dict[str, Any]) -> Any:
    return body.get("errorcode") or body.get("errorCode")


def _read(parsed: Any) -> tuple[object, object]:
    if not isinstance(parsed, dict):
        return None, None
    return _code(parsed), parsed.get("message")
