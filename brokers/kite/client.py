import hashlib
import os
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

import httpx

from ..network.http import http_client
from ..network.route import Route
from ..shared.base import (
    Answer,
    BrokerError,
    BrokerSpec,
    BrokerUnreachable,
    CodeChallenge,
    CredentialField,
    LoginMethod,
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
from ..shared.funds import COMMODITY, EQUITY, Funds, FundsRow, amount, section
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
from . import cli_login, history

API = os.environ.get("KITE_API_URL") or "https://api.kite.trade"
WEB = (os.environ.get("KITE_WEB_URL") or "https://kite.zerodha.com").rstrip("/")
TIMEOUT = httpx.Timeout(20.0)
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)"

FINAL_STATES: dict[str, OrderState] = {
    "COMPLETE": "filled",
    "CANCELLED": "cancelled",
    "REJECTED": "rejected",
}

CONNECT_HELP = "Create an app in the Kite Connect developer console to get the API key and secret."
CONNECT_AUTO_HELP = (
    "Volrix signs in to Kite with your user ID, password and TOTP key, the same steps as the "
    "Kite login page. Approve the app once with a manual login first. Zerodha can change its "
    "login page; if automatic login stops working, log in manually."
)


class Kite:
    spec = BrokerSpec(
        id="kite",
        name="Zerodha Kite",
        fields=(
            CredentialField("api_key", "API key", "app", secret=False, help="From your Kite Connect app."),
            CredentialField("api_secret", "API secret", "app", help="Shown once when you create the app."),
            CredentialField("user_id", "Kite user ID", "auto_login", secret=False, placeholder="AB1234"),
            CredentialField("password", "Kite password", "auto_login"),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled external TOTP in Kite (not the 6-digit code).",
            ),
        ),
        console_url="https://developers.kite.trade/apps",
        console_help=CONNECT_HELP,
        redirect_help="Set this as the Redirect URL of your Kite Connect app.",
        auto_login_help=CONNECT_AUTO_HELP,
        default_test_symbol="IDEA",
        login_methods=(
            LoginMethod(
                id="connect",
                name="Kite Connect app",
                summary="Your own API key and secret from Zerodha's developer console.",
                console_help=CONNECT_HELP,
                auto_login_help=CONNECT_AUTO_HELP,
                fields=("api_key", "api_secret"),
            ),
            cli_login.METHOD,
        ),
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def _client(self, **kwargs: Any) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT, **kwargs)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return f"{WEB}/connect/login?" + urlencode(
            {"v": "3", "api_key": credentials["api_key"], "redirect_params": urlencode({"state": state})}
        )

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        if params.get("status") not in (None, "success") or not params.get("request_token"):
            raise BrokerError("Kite login was cancelled or didn't finish. Try logging in again.")
        return await self._exchange(credentials, params["request_token"])

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        if cli_login.uses_cli(credentials):
            return await self._cli_auto_login(credentials)
        request_token = await self._web_login(credentials)
        return await self._exchange(credentials, request_token)

    async def _cli_auto_login(self, credentials: dict[str, str]) -> Session:
        if not credentials.get("password") or not credentials.get("totp_secret"):
            raise BrokerError(
                "Automatic login needs your Kite password and TOTP key. Add them with Edit details, or log "
                "in with a code."
            )
        async with self._client() as client:
            challenge = await cli_login.start(client, credentials)
            if all(method.id != "totp" for method in challenge.methods):
                raise BrokerError(
                    "Kite didn't offer TOTP for this login. Turn on external TOTP in your Kite security "
                    "settings, or log in with a code."
                )
            code = totp_now(credentials["totp_secret"])
            return await cli_login.finish(client, credentials, challenge.request_id, "totp", code)

    async def start_code_login(self, credentials: dict[str, str]) -> CodeChallenge:
        async with self._client() as client:
            return await cli_login.start(client, credentials)

    async def send_login_code(self, credentials: dict[str, str], request_id: str) -> None:
        async with self._client() as client:
            await cli_login.send_code(client, credentials, request_id)

    async def finish_code_login(
        self, credentials: dict[str, str], request_id: str, method: str, code: str
    ) -> Session:
        async with self._client() as client:
            return await cli_login.finish(client, credentials, request_id, method, code)

    async def _exchange(self, credentials: dict[str, str], request_token: str) -> Session:
        checksum = hashlib.sha256(
            (credentials["api_key"] + request_token + credentials["api_secret"]).encode()
        ).hexdigest()
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                "/session/token",
                data={
                    "api_key": credentials["api_key"],
                    "request_token": request_token,
                    "checksum": checksum,
                },
                during_login=True,
            )
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise BrokerError("Kite didn't return an access token. Try logging in again.", reply=answer.reply)
        return Session(
            access_token=token,
            expires_at=next_ist(time(6, 0), now=datetime.now(UTC)),
            client_id=data.get("user_id"),
            user_name=data.get("user_name"),
        )

    async def _web_login(self, credentials: dict[str, str]) -> str:
        headers = {"User-Agent": USER_AGENT, "X-Kite-Version": "3"}
        async with self._client(headers=headers, follow_redirects=False) as web:
            start = f"{WEB}/connect/login?" + urlencode({"v": "3", "api_key": credentials["api_key"]})
            login_page, token, _ = await _follow_kite(web, start)
            if token:
                return token

            login, answer = await _web_json(
                web, "/api/login", {"user_id": credentials["user_id"], "password": credentials["password"]}
            )
            request_id = login.get("request_id")
            if not request_id:
                raise BrokerError("Kite didn't accept the user ID and password.", reply=answer.reply)
            if login.get("twofa_type") != "totp":
                raise BrokerError(
                    "Kite asked for a code other than TOTP. Enable external TOTP in your Kite "
                    "security settings, or log in manually.",
                    reply=answer.reply,
                )
            await _web_json(
                web,
                "/api/twofa",
                {
                    "user_id": credentials["user_id"],
                    "request_id": request_id,
                    "twofa_value": totp_now(credentials["totp_secret"]),
                    "twofa_type": "totp",
                    "skip_totp": "true",
                },
            )

            separator = "&" if "?" in login_page else "?"
            _, token, answer = await _follow_kite(web, login_page + separator + "skip_session=true")
            if not token:
                raise BrokerError(
                    "Kite didn't return to the app after signing in. Log in manually once to approve "
                    "the app, then try automatic login again.",
                    reply=answer.reply if answer else None,
                )
            return token

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            data = await _call(client, "GET", "/user/profile", **_access(credentials, session))
        return {"client_id": data.get("user_id"), "user_name": data.get("user_name")}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            data = await _call(client, "GET", "/user/margins", **_access(credentials, session))
        rows = []
        for key, label in (("equity", EQUITY), ("commodity", COMMODITY)):
            segment = section(section(data).get(key))
            if not segment or segment.get("enabled") is False:
                continue
            available, utilised = section(segment.get("available")), section(segment.get("utilised"))
            rows.append(
                FundsRow(
                    label,
                    available_margin=amount(segment.get("net")),
                    used_margin=amount(utilised.get("debits")),
                    cash=amount(available.get("cash")),
                    collateral=amount(available.get("collateral")),
                )
            )
        return Funds(tuple(rows))

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        key = f"{exchange}:{symbol}"
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client, "GET", "/quote/ltp", params={"i": key}, **_access(credentials, session)
                )
            except _PermissionDenied:
                return None
        row = data.get(key) if isinstance(data, dict) else None
        if not isinstance(row, dict) or row.get("last_price") is None:
            raise BrokerError(f"Kite doesn't know the symbol {symbol} on {exchange}.", reply=answer.reply)
        return Decimal(str(row["last_price"]))

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices("kite", items, lambda chunk: self._ltp(credentials, session, chunk), pacer)

    async def _ltp(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        names = {
            f"{item.exchange}:{item.symbol}": item.key for item in items if item.symbol and item.exchange
        }
        if not names:
            return {}
        async with self._client() as client:
            try:
                data = await _call(
                    client,
                    "GET",
                    "/quote/ltp",
                    params=[("i", name) for name in names],
                    **_access(credentials, session),
                )
            except _PermissionDenied as exc:
                raise PermissionDenied(
                    "This Kite app has no access to market quotes.", reply=exc.reply
                ) from None
        data = data if isinstance(data, dict) else {}
        prices = {}
        for name, key in names.items():
            row = data.get(name)
            price = positive(row.get("last_price")) if isinstance(row, dict) else None
            if price is not None:
                prices[key] = price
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
            for first, last in spans(start, end, chunk_days("kite", daily)):
                await pace(pacer)
                try:
                    data = await _call(
                        client,
                        "GET",
                        f"/instruments/historical/{quote(item.token, safe='')}/{'day' if daily else 'minute'}",
                        params=history.params(first, last, oi, until if last == end else None),
                        **_access(credentials, session),
                    )
                except _PermissionDenied as exc:
                    raise NoHistoryAccess(
                        "This Kite app has no access to historical data. Add the historical data add-on "
                        "to the app in the Kite Connect developer console.",
                        reply=exc.reply,
                    ) from None
                rows.extend(history.parse(data, oi))
        return ordered(rows, start, end, until)

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        variety = "amo" if order.after_market else "regular"
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                f"/orders/{variety}",
                **_access(credentials, session),
                data={
                    "tradingsymbol": order.symbol,
                    "exchange": order.exchange,
                    "transaction_type": "BUY",
                    "order_type": "LIMIT",
                    "quantity": str(order.quantity),
                    "product": "CNC",
                    "price": str(order.price),
                    "validity": "DAY",
                    "tag": order.tag,
                },
            )
        order_id = data.get("order_id") if isinstance(data, dict) else None
        if not order_id:
            raise BrokerError(
                "Kite accepted the request but returned no order ID. Check your Kite order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, str(order_id), after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            rows = await _call(
                client, "GET", f"/orders/{quote(order_id, safe='')}", **_access(credentials, session)
            )
        if not isinstance(rows, list) or not rows:
            return OrderResult(order_id, "pending", "SUBMITTED")
        latest = rows[-1]
        status = str(latest.get("status") or "").upper()
        return OrderResult(
            order_id=order_id,
            state=FINAL_STATES.get(status, "pending" if status else "unknown"),
            broker_status=status or None,
            exchange_order_id=latest.get("exchange_order_id") or None,
            message=safe_message(latest.get("status_message")),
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
        variety = "amo" if after_market else "regular"
        async with self._client() as client:
            await _call(
                client,
                "DELETE",
                f"/orders/{variety}/{quote(order_id, safe='')}",
                **_access(credentials, session),
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)


class _PermissionDenied(PermissionDenied):
    pass


def _access(credentials: dict[str, str], session: Session) -> dict[str, Any]:
    """Where to send a logged-in request, and the headers that authorise it."""
    auth = {"Authorization": f"token {credentials['api_key']}:{session.access_token}"}
    if cli_login.uses_cli(credentials):
        return {"api": cli_login.API, "headers": {**auth, **cli_login.headers(credentials)}}
    return {"api": API, "headers": auth}


async def _call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    api: str | None = None,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> Any:
    data, _ = await _answer(
        client, method, path, api=api, headers=headers, during_login=during_login, **kwargs
    )
    return data


async def _answer(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    api: str | None = None,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    try:
        response = await client.request(
            method, (api or API) + path, headers={"X-Kite-Version": "3", **(headers or {})}, **kwargs
        )
    except httpx.TransportError as exc:
        raise transport_failure("Kite", exc) from None
    body = json_or_none(response)
    answer = Answer("kite", response, body, _said)
    if response.is_success and isinstance(body, dict) and body.get("status") == "success":
        return body.get("data"), answer
    if response.is_success and not (isinstance(body, dict) and body.get("status") == "error"):
        raise UnreadableAnswer("Kite sent an answer Volrix couldn't read.", reply=answer.reply)

    body = body if isinstance(body, dict) else {}
    message = safe_message(body.get("message"))
    error_type = body.get("error_type")
    reply = answer.reply
    if error_type == "TokenException" and not during_login:
        raise SessionExpired("Your Kite session has expired. Log in again.", reply=reply)
    if error_type == "PermissionException":
        raise _PermissionDenied(message or "Your Kite app doesn't have permission for this.", reply=reply)
    if response.status_code == 429:
        raise RateLimited("Kite is rate limiting requests. Wait a few seconds and try again.", reply=reply)
    if response.status_code >= 500:
        raise BrokerUnreachable(
            message or "Kite had a problem handling the request. Try again.", body=body, reply=reply
        )
    raise BrokerError(
        message or f"Kite rejected the request (HTTP {response.status_code}).", body=body, reply=reply
    )


async def _web_json(web: httpx.AsyncClient, path: str, data: dict[str, str]) -> tuple[dict[str, Any], Answer]:
    try:
        response = await web.post(WEB + path, data=data)
    except httpx.TransportError as exc:
        raise transport_failure("Kite", exc) from None
    body = json_or_none(response)
    answer = Answer("kite", response, body, _said)
    if response.is_success and isinstance(body, dict) and body.get("status") == "success":
        return body.get("data") or {}, answer
    message = safe_message(body.get("message")) if isinstance(body, dict) else None
    if response.status_code >= 500 or response.status_code == 429:
        raise BrokerUnreachable(
            message or "Kite's login service had a problem. Try again.", reply=answer.reply
        )
    raise BrokerError(message or "Kite didn't accept the login details.", reply=answer.reply)


def _said(body: Any) -> tuple[object, object]:
    if not isinstance(body, dict):
        return None, None
    return body.get("error_type"), body.get("message")


async def _follow_kite(
    web: httpx.AsyncClient, url: str, max_hops: int = 10
) -> tuple[str, str | None, Answer | None]:
    answer = None
    for _ in range(max_hops):
        try:
            response = await web.get(url)
        except httpx.TransportError as exc:
            raise transport_failure("Kite", exc) from None
        answer = Answer("kite", response, json_or_none(response), _said)
        if not response.is_redirect:
            if response.status_code >= 400:
                raise BrokerError("Kite rejected the login request. Check the API key.", reply=answer.reply)
            return url, None, answer
        target = urljoin(url, response.headers.get("location", ""))
        token = parse_qs(urlsplit(target).query).get("request_token", [None])[0]
        if token:
            return url, token, answer
        if urlsplit(target).hostname != urlsplit(WEB).hostname:
            raise BrokerError(
                "Kite redirected somewhere unexpected during login. Log in manually.", reply=answer.reply
            )
        url = target
    raise BrokerError(
        "Kite redirected too many times during login. Log in manually.",
        reply=answer.reply if answer else None,
    )
