import base64
import hashlib
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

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
    broker_reply,
    json_or_none,
    next_ist,
    safe_message,
    totp_now,
    transport_failure,
)
from ..shared.funds import COMMODITY, EQUITY, Funds, FundsRow, amount, is_empty, section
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

API = "https://api-t1.fyers.in/api/v3"
DATA = "https://api-t1.fyers.in/data"
VAGATOR = "https://api-t2.fyers.in/vagator/v2"
TIMEOUT = httpx.Timeout(20.0)
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)"
TOKEN_ERRORS = {-8, -15, -16, -17}

STATES: dict[int, tuple[OrderState, str]] = {
    1: ("cancelled", "CANCELLED"),
    2: ("filled", "TRADED"),
    4: ("pending", "TRANSIT"),
    5: ("rejected", "REJECTED"),
    6: ("pending", "PENDING"),
    7: ("cancelled", "EXPIRED"),
}


class Fyers:
    spec = BrokerSpec(
        id="fyers",
        name="FYERS",
        fields=(
            CredentialField(
                "app_id",
                "App ID",
                "app",
                secret=False,
                placeholder="XB12345-100",
                help="From your app in the FYERS API dashboard, including the -100 suffix.",
            ),
            CredentialField(
                "secret_key", "Secret ID", "app", help="The app's secret, shown next to the App ID."
            ),
            CredentialField("fy_id", "FYERS client ID", "auto_login", secret=False, placeholder="XA01234"),
            CredentialField("pin", "PIN", "auto_login", help="Your 4-digit FYERS login PIN."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled external TOTP in FYERS (not the 6-digit code).",
            ),
        ),
        console_url="https://myapi.fyers.in/dashboard",
        console_help="Create an individual app in the FYERS API dashboard to get the App ID and Secret ID.",
        redirect_help="Set this as the Redirect URL of your FYERS app. It must match exactly.",
        auto_login_help=(
            "Volrix logs in with your client ID, a TOTP code and your PIN, the same steps as the FYERS "
            "login page. FYERS doesn't document this flow and can change it; if automatic login stops "
            "working, log in manually."
        ),
        default_test_symbol="IDEA",
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def _client(self, **kwargs: Any) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT, **kwargs)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return f"{API}/generate-authcode?" + urlencode(
            {
                "client_id": credentials["app_id"],
                "redirect_uri": redirect_url,
                "response_type": "code",
                "state": state,
            }
        )

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        if params.get("s") == "error" or not params.get("auth_code"):
            message = safe_message(params.get("message"))
            reply = broker_reply("fyers", None, params.get("code"), params.get("message"))
            raise BrokerError(
                message or "FYERS login was cancelled or didn't finish. Try logging in again.",
                reply=reply if reply.code or reply.message else None,
            )
        return await self._exchange(credentials, params["auth_code"])

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        auth_code = await self._web_login(credentials, redirect_url)
        return await self._exchange(credentials, auth_code)

    async def _exchange(self, credentials: dict[str, str], auth_code: str) -> Session:
        app_hash = hashlib.sha256(f"{credentials['app_id']}:{credentials['secret_key']}".encode()).hexdigest()
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "POST",
                f"{API}/validate-authcode",
                json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
                during_login=True,
            )
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise BrokerError(
                "FYERS didn't return an access token. Check the App ID and Secret ID.", reply=answer.reply
            )
        session = Session(access_token=token, expires_at=next_ist(time(6, 30), now=datetime.now(UTC)))
        try:
            profile = await self.verify(credentials, session)
        except BrokerError:
            return session
        return Session(token, session.expires_at, profile.get("client_id"), profile.get("user_name"))

    async def _web_login(self, credentials: dict[str, str], redirect_url: str) -> str:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        async with self._client(headers=headers, follow_redirects=False) as web:
            step, _ = await _vagator(
                web, "send_login_otp_v2", {"fy_id": _b64(credentials["fy_id"]), "app_id": "2"}
            )
            step, _ = await _vagator(
                web,
                "verify_otp",
                {"request_key": step.get("request_key"), "otp": totp_now(credentials["totp_secret"])},
            )
            step, answer = await _vagator(
                web,
                "verify_pin_v2",
                {
                    "request_key": step.get("request_key"),
                    "identity_type": "pin",
                    "identifier": _b64(credentials["pin"]),
                },
            )
            login_token = (step.get("data") or {}).get("access_token")
            if not login_token:
                raise BrokerError("FYERS didn't accept the PIN.", reply=answer.reply)

            app_id, _, app_type = credentials["app_id"].partition("-")
            try:
                response = await web.post(
                    f"{API}/token",
                    headers={"Authorization": f"Bearer {login_token}"},
                    json={
                        "fyers_id": credentials["fy_id"],
                        "app_id": app_id,
                        "redirect_uri": redirect_url,
                        "appType": app_type or "100",
                        "code_challenge": "",
                        "state": "volrix",
                        "scope": "",
                        "nonce": "",
                        "response_type": "code",
                        "create_cookie": True,
                    },
                )
            except httpx.TransportError as exc:
                raise transport_failure("FYERS", exc) from None
            body = json_or_none(response)
            target = (body.get("Url") if isinstance(body, dict) else None) or response.headers.get(
                "location", ""
            )
            auth_code = parse_qs(urlsplit(target).query).get("auth_code", [None])[0]
            if not auth_code:
                message = safe_message(body.get("message")) if isinstance(body, dict) else None
                raise BrokerError(
                    message
                    or "FYERS didn't issue an auth code for the app. Log in manually once to approve the app, "
                    "and check that its Redirect URL matches.",
                    reply=Answer("fyers", response, body, _said).reply,
                )
            return auth_code

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            body = await _call(client, "GET", f"{API}/profile", headers=_auth(credentials, session))
        data = body.get("data") or {}
        return {"client_id": data.get("fy_id"), "user_name": data.get("name")}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            body = await _call(client, "GET", f"{API}/funds", headers=_auth(credentials, session))
        limits = body.get("fund_limit")
        by_title = {
            " ".join(str(row.get("title") or "").lower().split()): row
            for row in (limits if isinstance(limits, list) else [])
            if isinstance(row, dict)
        }

        def figure(title: str, key: str) -> Decimal | None:
            return amount(section(by_title.get(title)).get(key))

        rows = []
        for key, label in (("equityAmount", EQUITY), ("commodityAmount", COMMODITY)):
            row = FundsRow(
                label,
                available_margin=figure("available balance", key),
                used_margin=figure("utilized amount", key),
                cash=figure("clear balance", key),
                collateral=figure("collaterals", key),
            )
            if label == EQUITY or not is_empty(row):
                rows.append(row)
        return Funds(tuple(rows))

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        name = _symbol(exchange, symbol)
        async with self._client() as client:
            body, answer = await _answer(
                client, "GET", f"{DATA}/quotes", params={"symbols": name}, headers=_auth(credentials, session)
            )
        rows = body.get("d") or []
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        price = (row.get("v") or {}).get("lp") if row.get("s") == "ok" else None
        if price is None:
            raise BrokerError(f"FYERS doesn't know the symbol {symbol} on {exchange}.", reply=answer.reply)
        return Decimal(str(price))

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices(
            "fyers", items, lambda chunk: self._quotes(credentials, session, chunk), pacer
        )

    async def _quotes(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        names = {item.symbol: item.key for item in items if item.symbol}
        if not names:
            return {}
        async with self._client() as client:
            body = await _call(
                client,
                "GET",
                f"{DATA}/quotes",
                params={"symbols": ",".join(names)},
                headers=_auth(credentials, session),
            )
        prices = {}
        for row in body.get("d") or []:
            if not isinstance(row, dict) or row.get("s") != "ok" or row.get("n") not in names:
                continue
            price = positive((row.get("v") or {}).get("lp"))
            if price is not None:
                prices[names[row["n"]]] = price
        return prices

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
            for first, last in spans(start, end, chunk_days("fyers", daily)):
                await pace(pacer)
                try:
                    body = await _call(
                        client,
                        "GET",
                        f"{DATA}/history",
                        params=history.params(item.symbol, first, last, oi, daily),
                        headers=_auth(credentials, session),
                    )
                except (SessionExpired, RateLimited, BrokerUnreachable):
                    raise
                except BrokerError as exc:
                    error = history.failure(exc)
                    if error is None:
                        continue
                    raise error from None
                rows.extend(history.parse(body, oi))
        return ordered(rows, start, end, until)

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "POST",
                f"{API}/orders/sync",
                headers=_auth(credentials, session),
                json={
                    "symbol": _symbol(order.exchange, order.symbol),
                    "qty": order.quantity,
                    "type": 1,
                    "side": 1,
                    "productType": "CNC",
                    "limitPrice": float(order.price),
                    "stopPrice": 0,
                    "validity": "DAY",
                    "disclosedQty": 0,
                    "offlineOrder": order.after_market,
                    "stopLoss": 0,
                    "takeProfit": 0,
                    "orderTag": order.tag,
                },
            )
        order_id = str(body.get("id") or "")
        if not order_id:
            raise BrokerError(
                "FYERS accepted the request but returned no order ID. Check your FYERS order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            body = await _call(
                client, "GET", f"{API}/orders", params={"id": order_id}, headers=_auth(credentials, session)
            )
        rows = body.get("orderBook") or []
        if not rows:
            return OrderResult(order_id, "pending", "SUBMITTED")
        row = rows[0]
        state, label = STATES.get(row.get("status"), ("unknown", None))
        return OrderResult(
            order_id=order_id,
            state=state,
            broker_status=label or (str(row.get("status")) if row.get("status") is not None else None),
            exchange_order_id=str(row.get("exchOrdId") or "") or None,
            message=safe_message(row.get("message")),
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
                client,
                "DELETE",
                f"{API}/orders/sync",
                json={"id": order_id},
                headers=_auth(credentials, session),
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)


def _b64(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


def _symbol(exchange: str, symbol: str) -> str:
    return f"{exchange}:{symbol}-EQ"


def _auth(credentials: dict[str, str], session: Session) -> dict[str, str]:
    return {"Authorization": f"{credentials['app_id']}:{session.access_token}"}


async def _call(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    body, _ = await _answer(client, method, url, headers=headers, during_login=during_login, **kwargs)
    return body


async def _answer(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await client.request(method, url, headers=headers, **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("FYERS", exc) from None
    body = json_or_none(response)
    answer = Answer("fyers", response, body, _said)
    if isinstance(body, dict) and body.get("s") == "ok" and response.is_success:
        return body, answer
    reply = answer.reply
    if response.is_success and not (isinstance(body, dict) and body.get("s")):
        raise UnreadableAnswer("FYERS sent an answer Volrix couldn't read.", reply=reply)
    body = body if isinstance(body, dict) else {}
    message = safe_message(body.get("message"))
    if body.get("code") in TOKEN_ERRORS and not during_login:
        raise SessionExpired("Your FYERS session has expired. Log in again.", reply=reply)
    if response.status_code == 429:
        raise RateLimited("FYERS is rate limiting requests. Wait a few seconds and try again.", reply=reply)
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "FYERS had a problem handling the request. Try again.", body=body, reply=reply
        )
    raise BrokerError(
        message or f"FYERS rejected the request (HTTP {response.status_code}).", body=body, reply=reply
    )


async def _vagator(
    web: httpx.AsyncClient, path: str, payload: dict[str, Any]
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await web.post(f"{VAGATOR}/{path}", json=payload)
    except httpx.TransportError as exc:
        raise transport_failure("FYERS", exc) from None
    body = json_or_none(response)
    answer = Answer("fyers", response, body, _said)
    if response.is_success and isinstance(body, dict) and body.get("s") == "ok":
        return body, answer
    message = safe_message(body.get("message")) if isinstance(body, dict) else None
    raise BrokerError(message or "FYERS didn't accept the login details.", reply=answer.reply)


def _said(body: Any) -> tuple[object, object]:
    if not isinstance(body, dict):
        return None, None
    return body.get("code"), body.get("message")
