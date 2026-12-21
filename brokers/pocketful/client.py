from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import httpx

from core.trading.orders import Status

from ..network.http import http_client
from ..network.route import Route
from ..shared.base import (
    Answer,
    BrokerError,
    BrokerReply,
    BrokerSpec,
    BrokerUnreachable,
    CredentialField,
    OrderResult,
    OrderState,
    RateLimited,
    RouteError,
    Session,
    SessionExpired,
    TestOrderRequest,
    broker_reply,
    json_or_none,
    next_ist,
    safe_message,
    transport_failure,
)
from ..shared.funds import ALL, Funds, FundsRow, amount, first, total
from ..shared.history import HISTORY, HistoryItem, Row, borrowed, history_client, ordered, pace, spans
from ..shared.orders import OrderSpec, text
from ..shared.quotes import Pacer, QuoteItem, paced_prices, positive
from . import api, history
from .orders import STATUS, execution_type, raw_status, reason, request

HOST = urlsplit(api.API).hostname
NO_QUOTE_SEGMENTS = frozenset({"MCX_FO"})
OAUTH_HOSTS = {HOST, "trade.pocketful.in"}
JSON = {"Accept": "application/json"}
SCOPE = "orders holdings"
TOTP_QUESTION = "100"
MAX_HOPS = 10
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)"

STATES: dict[Status, OrderState] = {
    Status.PENDING: "pending",
    Status.EXECUTED: "filled",
    Status.CANCELLED: "cancelled",
    Status.REJECTED: "rejected",
}


class Pocketful:
    spec = BrokerSpec(
        id="pocketful",
        name="Pocketful",
        fields=(
            CredentialField(
                "app_id",
                "App ID",
                "app",
                secret=False,
                help="The App ID (client ID) of your app on the Pocketful API portal.",
            ),
            CredentialField("app_secret", "App secret", "app", help="Shown next to the App ID."),
            CredentialField(
                "client_id",
                "Client ID",
                "app",
                secret=False,
                help="Your Pocketful trading account ID, the one you log in with. Every API call needs it.",
            ),
            CredentialField("password", "Pocketful password", "auto_login"),
            CredentialField("mpin", "MPIN", "auto_login", help="The PIN you enter after your password."),
        ),
        console_url="https://api.pocketful.in/login",
        console_help=(
            "Create an app on the Pocketful API portal to get the App ID and App secret. Register this "
            "server's public IP as the app's static IP: Pocketful only takes orders from it."
        ),
        redirect_help="Set this as the custom Redirect URL of your Pocketful app. It must match exactly.",
        auto_login_help=(
            "Volrix signs in with your client ID, password and MPIN through the login API of "
            "Pocketful's official SDK, then approves the app's OAuth login like the Pocketful login page. "
            "Pocketful doesn't document that last step and can change it; if automatic login stops "
            "working, log in manually."
        ),
        default_test_symbol="IDEA",
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route
        self._tokens: dict[tuple[str, str], str] = {}

    def _client(self, **kwargs: Any) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=api.TIMEOUT, **kwargs)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return _authorize_url(credentials, state, redirect_url)

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        if params.get("error"):
            raise BrokerError(_oauth_refusal(params), reply=_oauth_reply(params))
        code = params.get("code")
        if not code:
            raise BrokerError("Pocketful login was cancelled or didn't finish. Try logging in again.")
        return await self._exchange(credentials, code, redirect_url)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        if not redirect_url:
            raise BrokerError("Automatic login to Pocketful needs this account's redirect URL.")
        if not credentials.get("password") or not credentials.get("mpin"):
            raise BrokerError(
                "Automatic login to Pocketful needs your password and MPIN. Add them with Edit details."
            )
        state = secrets.token_urlsafe(16)
        headers = {"User-Agent": USER_AGENT, "x-device-type": "web"}
        async with self._client(headers=headers, follow_redirects=False) as web:
            found = await _follow(
                web, _authorize_url(credentials, state, redirect_url), redirect_url, "authorize"
            )
            if found.kind == "login":
                user_token = await _user_login(web, credentials)
                target = await _approve(web, found.value, user_token)
                found = await _follow(web, target, redirect_url, "login approval")
            if found.kind != "redirect":
                raise _step_error(
                    "login approval", "Pocketful asked to sign in again", _hop_reply(found.response)
                )
        params = found.params
        if params.get("error"):
            raise BrokerError(_oauth_refusal(params), reply=_oauth_reply(params, found.response))
        if params.get("state") != state:
            raise _step_error(
                "redirect", "the state Pocketful sent back doesn't match", _hop_reply(found.response)
            )
        code = params.get("code")
        if not code:
            raise _step_error("redirect", "the redirect has no code", _hop_reply(found.response))
        return await self._exchange(credentials, code, redirect_url)

    async def _exchange(self, credentials: dict[str, str], code: str, redirect_url: str) -> Session:
        if not redirect_url:
            raise BrokerError("Volrix needs this account's redirect URL to finish a Pocketful login.")
        async with self._client() as client:
            try:
                response = await client.post(
                    f"{api.API}/oauth2/token",
                    auth=(credentials["app_id"], credentials["app_secret"]),
                    data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_url},
                    headers={"Accept": "application/json"},
                )
            except httpx.TransportError as exc:
                raise transport_failure("Pocketful", exc) from None
        body = api.mapping(json_or_none(response))
        token = body.get("access_token")
        if response.is_success and isinstance(token, str) and token.strip():
            return await self._session(credentials, token.strip())
        reply = Answer(api.BROKER, response, body, _token_fields).reply
        if response.status_code == 429:
            raise RateLimited("Pocketful is rate limiting logins. Wait a minute and try again.", reply=reply)
        if response.status_code >= 500:
            raise BrokerUnreachable("Pocketful's login service had a problem. Try again.", reply=reply)
        raise BrokerError(_token_refusal(response.status_code, body), reply=reply)

    async def _session(self, credentials: dict[str, str], token: str) -> Session:
        expected = (credentials.get("client_id") or "").strip()
        session = Session(
            access_token=token,
            expires_at=next_ist(time(0, 0), now=datetime.now(UTC)),
            client_id=expected or None,
        )
        try:
            profile = await self.verify(credentials, session)
        except SessionExpired as exc:
            raise BrokerError(
                "Pocketful issued a token but then refused it. Try logging in again.", reply=exc.reply
            ) from None
        except BrokerError:
            return session
        found = profile.get("client_id")
        if found and expected and found.upper() != expected.upper():
            raise BrokerError(
                f"This Pocketful login is for client {found}, but the account's Client ID is {expected}. "
                "Log in with that Pocketful account, or correct the Client ID."
            )
        return Session(token, session.expires_at, found or expected or None, profile.get("user_name"))

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            body = await api.call(
                client, "GET", "/api/v1/user/profile", session, params={"client_id": credentials["client_id"]}
            )
        data = api.data_of(body)
        return {"client_id": text(data.get("client_id")), "user_name": text(data.get("name"))}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            body = await api.call(
                client,
                "GET",
                "/api/v2/funds/view",
                session,
                params={"client_id": credentials["client_id"], "type": "all"},
            )
        values = api.data_of(body).get("values")
        table: dict[str, object] = {}
        for pair in values if isinstance(values, list) else []:
            if isinstance(pair, list) and len(pair) >= 2:
                table[" ".join(str(pair[0]).lower().split())] = pair[1]
        collateral = amount(table.get("total pledge collateral"))
        if collateral is None:
            collateral = total(
                *(value for label, value in table.items() if label.endswith("collateral benefit")),
                table.get("manual collateral"),
            )
        used = amount(table.get("margin used"))
        return Funds(
            (
                FundsRow(
                    ALL,
                    available_margin=first(table, "available margin", "available"),
                    used_margin=used,
                    cash=amount(table.get("cash deposit")),
                    collateral=collateral,
                ),
            ),
            note=None if used is not None else "Pocketful's answer had no margin-used row.",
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
    ) -> list[Row]:
        history.exchange(item)
        client_id = session.client_id or credentials.get("client_id", "")
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            for first, last in spans(start, end, HISTORY["pocketful"].max_days):
                await pace(pacer)
                body, answer = await api.fetch(
                    client,
                    "GET",
                    history.PATH,
                    session,
                    params=history.params(item, first, last, until if last == end else None),
                    envelope=False,
                    headers={"clientid": client_id},
                )
                rows.extend(history.parse(body, item, answer))
        return ordered(rows, start, end, until)

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        wanted = [i for i in items if i.exchange and i.broker_token and i.segment not in NO_QUOTE_SEGMENTS]
        async with self._client() as client:
            return await paced_prices(
                "pocketful", wanted, lambda chunk: self._prices(client, session, chunk), pacer
            )

    async def _prices(self, client: httpx.AsyncClient, session: Session, items) -> dict[str, Decimal]:
        prices = {}
        for item in items:
            try:
                found = await api.last_price(client, session, item.exchange.upper(), str(item.broker_token))
            except (SessionExpired, RateLimited, RouteError):
                raise
            except BrokerError as exc:
                if not exc.body:
                    raise
                continue
            price = positive(found)
            if price is not None:
                prices[item.key] = price
        return prices

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        token = await self._token(session, exchange, symbol)
        async with self._client() as client:
            price = await api.last_price(client, session, exchange, token)
        if price is None:
            raise BrokerError(f"Pocketful has no last price for {symbol} on {exchange}.")
        return price

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        token = await self._token(session, order.exchange, order.symbol)
        spec = OrderSpec(
            client_id=order.tag,
            segment=f"{order.exchange}_EQ",
            exchange=order.exchange,
            symbol=order.symbol,
            token=token,
            side="BUY",
            quantity=order.quantity,
            order_type="LIMIT",
            product="DELIVERY",
            price=order.price,
            after_market=order.after_market,
        )
        async with self._client() as client:
            body, answer = await api.fetch(
                client, "POST", "/api/v1/orders", session, json=request(spec, credentials["client_id"])
            )
        order_id = text(api.data_of(body).get("oms_order_id"))
        if not order_id:
            raise BrokerError(
                "Pocketful accepted the request but returned no order ID. Check your Pocketful order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            rows = await api.order_rows(client, credentials, session)
        for row in rows:
            if text(row.get("oms_order_id")) == order_id:
                raw = raw_status(row)
                exchange_id = text(row.get("exchange_order_id"))
                return OrderResult(
                    order_id=order_id,
                    state=STATES[STATUS(raw, row.get(api.BOOK_KEY))] if raw else "unknown",
                    broker_status=raw[:64] if raw else None,
                    exchange_order_id=None if exchange_id in (None, "0") else exchange_id,
                    message=reason(row),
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
            await api.cancel(client, credentials, session, order_id, execution_type(after_market))
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def _token(self, session: Session, exchange: str, symbol: str) -> str:
        key = (exchange, symbol)
        if key in self._tokens:
            return self._tokens[key]
        async with self._client() as client:
            body = await api.call(
                client, "GET", "/api/v1/search", session, params={"key": symbol}, envelope=False
            )
        rows = body.get("result")
        wanted = f"{symbol}-EQ" if exchange == "NSE" else symbol
        for row in rows if isinstance(rows, list) else []:
            if (
                isinstance(row, dict)
                and row.get("exchange") == exchange
                and wanted in (row.get("trading_symbol"), row.get("symbol"))
                and text(row.get("token"))
            ):
                self._tokens[key] = str(row["token"]).strip()
                return self._tokens[key]
        raise BrokerError(f"Pocketful doesn't know the symbol {symbol} on {exchange}.")


@dataclass(frozen=True)
class _Found:
    kind: str
    value: str = ""
    params: dict[str, str] = field(default_factory=dict)
    response: httpx.Response | None = None


def _authorize_url(credentials: dict[str, str], state: str, redirect_url: str) -> str:
    return f"{api.API}/oauth2/auth?" + urlencode(
        {
            "client_id": credentials["app_id"],
            "redirect_uri": redirect_url,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
        }
    )


def _query(url: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _is_redirect(url: str, redirect_url: str) -> bool:
    target, ours = urlsplit(url), urlsplit(redirect_url)
    return (target.scheme, target.netloc, target.path.rstrip("/")) == (
        ours.scheme,
        ours.netloc,
        ours.path.rstrip("/"),
    )


def _step_error(step: str, detail: str, reply: BrokerReply | None = None) -> BrokerError:
    return BrokerError(
        f"Automatic login to Pocketful stopped at the {step} step ({detail}). Log in manually; "
        "Pocketful may have changed its login.",
        reply=reply,
    )


def _hop_reply(response: httpx.Response | None) -> BrokerReply | None:
    return None if response is None else api.answer_of(response).reply


def _oauth_reply(params: dict[str, str], response: httpx.Response | None = None) -> BrokerReply:
    return broker_reply(api.BROKER, response, params.get("error"), params.get("error_description"))


def _token_fields(body: dict[str, Any]) -> tuple[object, object]:
    return body.get("error") or body.get("error_code"), body.get("error_description") or body.get("message")


def _redirect_mismatch() -> str:
    return (
        "Pocketful refused the login because the redirect URL doesn't match the app. Set the Redirect URL "
        "shown on this account as the custom Redirect URL of your Pocketful app, then log in again."
    )


def _oauth_refusal(params: dict[str, str]) -> str:
    error = (params.get("error") or "").strip()
    detail = " ".join(params.get(name) or "" for name in ("error_description", "error_hint"))
    if "redirect_uri" in detail:
        return _redirect_mismatch()
    if error == "access_denied":
        return "The Pocketful login was cancelled or the app wasn't approved. Try logging in again."
    if error == "invalid_client":
        return "Pocketful doesn't recognise this App ID. Check the App ID on the Pocketful API portal."
    if error == "invalid_scope":
        return (
            f"Pocketful refused the permissions Volrix asks for ({SCOPE}). Check the app on the API portal."
        )
    message = safe_message(params.get("error_description")) or safe_message(error)
    return f"Pocketful refused the login: {message}." if message else "Pocketful refused the login."


def _token_refusal(status: int, body: dict[str, Any]) -> str:
    error = str(body.get("error") or "")
    detail = " ".join(str(body.get(name) or "") for name in ("error_hint", "error_description"))
    if "redirect_uri" in detail:
        return _redirect_mismatch()
    if error == "invalid_client" or status == 401:
        return "Pocketful didn't accept the App ID and App secret. Check both on the Pocketful API portal."
    if error == "invalid_grant":
        return "This Pocketful login code was already used or has expired. Log in again."
    message = safe_message(body.get("error_description")) or safe_message(body.get("message"))
    return message or f"Pocketful didn't return an access token (HTTP {status}). Try logging in again."


def _classify(url: str, redirect_url: str, response: httpx.Response | None = None) -> _Found | None:
    query = _query(url)
    if _is_redirect(url, redirect_url):
        return _Found("redirect", params=query, response=response)
    if query.get("login_challenge"):
        return _Found("login", query["login_challenge"], response=response)
    if query.get("error"):
        raise BrokerError(_oauth_refusal(query), reply=_oauth_reply(query, response))
    return None


async def _follow(web: httpx.AsyncClient, url: str, redirect_url: str, step: str) -> _Found:
    response: httpx.Response | None = None
    for _ in range(MAX_HOPS):
        found = _classify(url, redirect_url, response)
        if found is not None:
            return found
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in OAUTH_HOSTS:
            raise _step_error(step, f"Pocketful redirected outside {HOST}", _hop_reply(response))
        url = parts._replace(netloc=HOST).geturl()
        try:
            response = await web.get(url)
        except httpx.TransportError as exc:
            raise transport_failure("Pocketful", exc) from None
        if not response.is_redirect:
            answer = api.answer_of(response)
            message = safe_message(answer.body.get("message"))
            raise _step_error(
                step,
                f"HTTP {response.status_code}" + (f": {message}" if message else ""),
                answer.reply,
            )
        url = urljoin(url, response.headers.get("location", ""))
    raise _step_error(step, "too many redirects", _hop_reply(response))


async def _approve(web: httpx.AsyncClient, login_challenge: str, user_token: str) -> str:
    path = "/api/v1/consenturl"
    try:
        response = await web.post(
            api.API + path,
            json={"login_challenge": login_challenge},
            headers={**JSON, "x-authorization-token": user_token},
        )
    except httpx.TransportError as exc:
        raise transport_failure("Pocketful", exc) from None
    answer = api.answer_of(response)
    body = answer.body
    target = api.data_of(body).get("redirect_url") if body.get("status") == "success" else None
    if not isinstance(target, str) or not target:
        message = safe_message(body.get("message"))
        raise _step_error(
            "login approval",
            f"POST {path} answered HTTP {response.status_code}" + (f": {message}" if message else ""),
            answer.reply,
        )
    return urljoin(api.API + path, target)


async def _login_json(
    web: httpx.AsyncClient, path: str, payload: dict[str, Any], refused: str
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await web.post(api.API + path, json=payload, headers=JSON)
    except httpx.TransportError as exc:
        raise transport_failure("Pocketful", exc) from None
    answer = api.answer_of(response)
    body = answer.body
    if response.is_success and body.get("status") == "success":
        return api.data_of(body), answer
    reply = answer.reply
    message = safe_message(body.get("message"))
    if response.status_code == 429:
        raise RateLimited(
            message or "Pocketful is rate limiting logins. Wait a minute and try again.", reply=reply
        )
    if response.status_code >= 500:
        raise BrokerUnreachable(message or "Pocketful's login service had a problem. Try again.", reply=reply)
    raise BrokerError(message or refused, reply=reply)


async def _user_login(web: httpx.AsyncClient, credentials: dict[str, str]) -> str:
    client_id = credentials["client_id"].strip()
    data, answer = await _login_json(
        web,
        "/api/v3/user/login",
        {"channel_id": client_id, "channel_secret": credentials["password"]},
        "Pocketful didn't accept the client ID and password.",
    )
    twofa = data.get("twofa") if isinstance(data.get("twofa"), dict) else {}
    twofa_token = twofa.get("twofa_token")
    questions = twofa.get("questions") if isinstance(twofa.get("questions"), list) else []
    asked = [q for q in questions if isinstance(q, dict) and "question_id" in q]
    question = next((q for q in asked if str(q["question_id"]) != TOTP_QUESTION), None)
    if not isinstance(twofa_token, str) or not twofa_token:
        raise _step_error("password login", "Pocketful sent no 2FA token", answer.reply)
    if question is None and asked:
        raise BrokerError(
            "Pocketful asked for a TOTP code instead of the MPIN. Automatic login answers with the MPIN; "
            "log in manually.",
            reply=answer.reply,
        )
    if question is None:
        raise _step_error("password login", "Pocketful sent no 2FA question", answer.reply)
    data, answer = await _login_json(
        web,
        "/api/v3/user/twofa",
        {
            "login_id": client_id,
            "twofa": [{"question_id": question["question_id"], "answer": credentials["mpin"].strip()}],
            "twofa_token": twofa_token,
            "type": "PIN",
            "device_type": "web",
        },
        "Pocketful didn't accept the MPIN.",
    )
    user_token = data.get("auth_token")
    if not isinstance(user_token, str) or not user_token:
        raise _step_error("MPIN", "Pocketful sent no session token", answer.reply)
    return user_token
