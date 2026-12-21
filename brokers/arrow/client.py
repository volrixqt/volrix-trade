import hashlib
import hmac
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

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
    PermissionDenied,
    RateLimited,
    Session,
    SessionExpired,
    TestOrderRequest,
    UnreadableAnswer,
    json_or_none,
    safe_message,
    totp_now,
    transport_failure,
)
from ..shared.funds import ALL, Funds, FundsRow, amount, section, total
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

API = (os.environ.get("ARROW_API_URL") or "https://edge.arrow.trade").rstrip("/")
AUTH = (os.environ.get("ARROW_AUTH_URL") or "https://api.arrow.trade").rstrip("/")
WEB = (os.environ.get("ARROW_WEB_URL") or "https://app.arrow.trade").rstrip("/")
TIMEOUT = httpx.Timeout(20.0)
SESSION_HOURS = 24
SESSION_MARGIN = timedelta(minutes=5)
PAISE = Decimal(100)
INDEX_QUOTE_SYMBOLS = {
    "26000": "NIFTY",
    "26009": "BANKNIFTY",
    "26037": "FINNIFTY",
    "26074": "MIDCPNIFTY",
    "26013": "NIFTYNXT50",
    "26017": "INDIA VIX",
    "999001": "SENSEX",
    "999012": "BANKEX",
}

FINAL_STATES: dict[str, OrderState] = {
    "COMPLETE": "filled",
    "CANCELLED": "cancelled",
    "REJECTED": "rejected",
}

CAPTCHA = (
    "Arrow wants a captcha for this login, which Volrix can't answer. Log in manually; automatic "
    "login can work again later."
)


class Arrow:
    spec = BrokerSpec(
        id="arrow",
        name="Arrow",
        fields=(
            CredentialField(
                "app_id", "App ID", "app", secret=False, help="From your app in Arrow's Trading API section."
            ),
            CredentialField("app_secret", "App secret", "app", help="Shown with the app ID."),
            CredentialField(
                "checksum_id",
                "Checksum ID",
                "app",
                help="Shown on the app's dashboard. Volrix uses it to check that a login really came from Arrow.",
            ),
            CredentialField("user_id", "Arrow user ID", "auto_login", secret=False, placeholder="AB1234"),
            CredentialField("password", "Arrow password", "auto_login"),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled TOTP on app.arrow.trade/profile (not the 6-digit code).",
            ),
        ),
        console_url="https://app.arrow.trade",
        console_help=(
            "In the Arrow app, click your profile icon, open Trading APIs and create an app (+ Create New) "
            "to get the app ID, app secret and checksum ID. Enter this server's static IP in the app's "
            "form: SEBI requires orders to come from a registered IP."
        ),
        redirect_help=(
            "Set this as the redirect URL of your Arrow app. Arrow refuses logins to any other address "
            "(Invalid redirect)."
        ),
        auto_login_help=(
            "Volrix signs in to Arrow with your user ID, password and TOTP key, the same steps as "
            "Arrow's official SDK. If Arrow asks for a captcha, log in manually."
        ),
        default_test_symbol="IDEA",
        echoes_state=False,
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def _client(self, **kwargs: Any) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT, **kwargs)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return f"{WEB}/app/login?" + urlencode({"appID": credentials["app_id"]})

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        token = params.get("request-token")
        if not token:
            raise BrokerError("Arrow login was cancelled or didn't finish. Try logging in again.")
        if not params.get("checksum"):
            raise BrokerError(
                "This address has no checksum, so Volrix can't check that it came from Arrow. Paste the "
                "full address Arrow sent you to."
            )
        verify_redirect(credentials, token, params["checksum"])
        return await self._exchange(credentials, token)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        async with self._client() as client:
            try:
                login, answer = await _answer(
                    client,
                    "POST",
                    AUTH + "/auth/app/login",
                    json={
                        "userID": credentials["user_id"],
                        "password": credentials["password"],
                        "captchaValue": "",
                        "captchaID": None,
                        "appID": credentials["app_id"],
                        "isAppLogin": True,
                    },
                    during_login=True,
                )
            except BrokerError as exc:
                if "captcha" in exc.message.lower():
                    raise BrokerError(CAPTCHA, reply=exc.reply) from None
                raise
            request_id = login.get("requestId") if isinstance(login, dict) else None
            if not request_id or _asks_captcha(login):
                raise BrokerError(CAPTCHA, reply=answer.reply)
            code = totp_now(credentials["totp_secret"])
            try:
                validated, answer = await _answer(
                    client,
                    "POST",
                    AUTH + "/auth/validate-2fa",
                    json={
                        "code": code,
                        "requestId": request_id,
                        "userID": credentials["user_id"],
                    },
                    during_login=True,
                )
            except (BrokerUnreachable, RateLimited):
                raise
            except BrokerError as exc:
                raise BrokerError(
                    f"Arrow didn't accept the TOTP code ({exc.message.rstrip('.')}). Check the TOTP key saved "
                    "for this account.",
                    reply=exc.reply,
                ) from None
        redirect = validated.get("redirectUrl") if isinstance(validated, dict) else None
        query = parse_qs(urlsplit(redirect).query) if isinstance(redirect, str) else {}
        token = query.get("request-token", [None])[0]
        checksum = query.get("checksum", [None])[0]
        if not token or not checksum:
            raise BrokerError(
                "Arrow didn't return a request token after the TOTP step. Log in manually once, then try "
                "automatic login again.",
                reply=answer.reply,
            )
        verify_redirect(credentials, token, checksum)
        return await self._exchange(credentials, token)

    async def _exchange(self, credentials: dict[str, str], request_token: str) -> Session:
        checksum = hashlib.sha256(
            f"{credentials['app_id']}:{credentials['app_secret']}:{request_token}".encode()
        ).hexdigest()
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                API + "/auth/app/authenticate-token",
                json={
                    "checkSum": checksum,
                    "checksum": checksum,
                    "token": request_token,
                    "appID": credentials["app_id"],
                },
                during_login=True,
            )
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise BrokerError(
                "Arrow didn't return an access token. Try logging in again.", reply=answer.reply
            )
        return Session(
            access_token=token,
            expires_at=datetime.now(UTC) + timedelta(hours=SESSION_HOURS) - SESSION_MARGIN,
            client_id=text_or_none(data.get("userID")),
            user_name=text_or_none(data.get("name")),
        )

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            data = await _call(client, "GET", API + "/user/details", headers=_auth(credentials, session))
        data = data if isinstance(data, dict) else {}
        return {"client_id": text_or_none(data.get("id")), "user_name": text_or_none(data.get("name"))}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            data = await _call(client, "GET", API + "/user/limits", headers=_auth(credentials, session))
        margin = section(section(data).get("margin"))
        allocations = section(data).get("allocations")
        segments = (
            [row for row in allocations if isinstance(row, dict)] if isinstance(allocations, list) else []
        )
        used = amount(margin.get("utilized"))
        available = amount(margin.get("usableMargin"))
        if available is None and (allocated := amount(margin.get("allocated"))) is not None:
            available = allocated - (used or 0)
        cash = amount(margin.get("totalCash"))
        if cash is None:
            cash = total(*(row.get("cashCurrent") for row in segments))
        collateral = amount(margin.get("totalNoncash"))
        if collateral is None:
            collateral = total(*(row.get("nonCashCurrent") for row in segments))
        return Funds(
            (FundsRow(ALL, available_margin=available, used_margin=used, cash=cash, collateral=collateral),)
        )

    def instrument_headers(self, credentials: dict[str, str], session: Session) -> dict[str, str]:
        return _auth(credentials, session)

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
        url = history.url(item, daily)
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            for first, last in spans(start, end, chunk_days("arrow", daily)):
                await pace(pacer)
                body, _ = await history.get(
                    client,
                    url,
                    _auth(credentials, session),
                    history.params(item, first, last, oi, until if last == end else None),
                )
                rows.extend(history.parse(body, oi))
        return ordered(rows, start, end, until)

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices("arrow", items, lambda chunk: self._ltp(credentials, session, chunk), pacer)

    async def _ltp(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        wanted = {
            str(item.broker_token): item
            for item in items
            if item.broker_token and item.symbol and item.exchange
        }
        if not wanted:
            return {}
        body = [
            {"exchange": item.exchange, "symbol": INDEX_QUOTE_SYMBOLS.get(token, item.symbol)}
            for token, item in wanted.items()
        ]
        async with self._client() as client:
            try:
                data = await _call(
                    client, "POST", API + "/info/quotes/ltp", headers=_auth(credentials, session), json=body
                )
            except _Forbidden as exc:
                raise PermissionDenied(
                    "This Arrow app has no access to market quotes.", reply=exc.reply
                ) from None
        prices = {}
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            item = wanted.get(str(row.get("token") or ""))
            paise = positive(row.get("ltp"))
            if item is not None and paise is not None:
                prices[item.key] = paise / PAISE
        return prices

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        if exchange != "NSE":
            return None
        async with self._client() as client:
            try:
                data, answer = await _answer(
                    client,
                    "POST",
                    API + "/info/quote/ltp",
                    headers=_auth(credentials, session),
                    json={"exchange": exchange, "symbol": cash_symbol(symbol)},
                )
            except _Forbidden:
                return None
        if not isinstance(data, dict) or data.get("ltp") is None:
            raise BrokerError(f"Arrow doesn't know the symbol {symbol} on {exchange}.", reply=answer.reply)
        try:
            paise = Decimal(str(data["ltp"]))
        except ArithmeticError:
            return None
        return (paise / PAISE).normalize() if paise > 0 else None

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        if order.after_market:
            raise BrokerError(
                "Arrow's API has no after-market order option, so place the test order while NSE is open."
            )
        async with self._client() as client:
            data, answer = await _answer(
                client,
                "POST",
                API + "/order/regular",
                headers=_auth(credentials, session),
                json={
                    "exchange": order.exchange,
                    "symbol": cash_symbol(order.symbol),
                    "quantity": str(order.quantity),
                    "transactionType": "B",
                    "order": "LMT",
                    "product": "C",
                    "price": str(order.price),
                    "validity": "DAY",
                    "triggerPrice": "0",
                    "disclosedQty": "0",
                    "remarks": order.tag,
                    "mpp": False,
                },
            )
        order_id = data.get("orderNo") if isinstance(data, dict) else None
        if not order_id:
            raise BrokerError(
                "Arrow accepted the request but returned no order number. Check your Arrow order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, str(order_id), after_market=False)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            rows = await _call(
                client, "GET", API + f"/order/{quote(order_id, safe='')}", headers=_auth(credentials, session)
            )
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return OrderResult(order_id, "pending", "SUBMITTED")
        latest = rows[0]
        status = str(latest.get("orderStatus") or "").upper()
        return OrderResult(
            order_id=order_id,
            state=FINAL_STATES.get(status, "pending" if status else "unknown"),
            broker_status=status or None,
            exchange_order_id=exchange_id(latest.get("exchangeOrderID")),
            message=safe_message(latest.get("rejectReason")),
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
                API + f"/order/regular/{quote(order_id, safe='')}",
                headers=_auth(credentials, session),
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)


class _Forbidden(PermissionDenied):
    pass


def redirect_checksum(credentials: dict[str, str], request_token: str) -> str:
    raw = f"{credentials['checksum_id']}:{credentials['app_id']}:{request_token}"
    return hashlib.sha256(raw.encode()).hexdigest()


def verify_redirect(credentials: dict[str, str], request_token: str, checksum: str) -> None:
    expected = redirect_checksum(credentials, request_token)
    if not hmac.compare_digest(expected, checksum.strip().lower()):
        raise BrokerError(
            "Arrow's login answer failed the checksum check, so it was not used. Check the checksum ID "
            "saved for this account, then log in again."
        )


def cash_symbol(symbol: str) -> str:
    return symbol if "-" in symbol else f"{symbol}-EQ"


def exchange_id(value: Any) -> str | None:
    out = text_or_none(value)
    return None if out in (None, "0") else out


def text_or_none(value: Any) -> str | None:
    out = str(value).strip() if value is not None else ""
    return out or None


def _asks_captcha(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    return any("captcha" in str(key).lower() and data[key] for key in data)


def _auth(credentials: dict[str, str], session: Session) -> dict[str, str]:
    return {"appID": credentials["app_id"], "token": session.access_token}


def _read(body: Any) -> tuple[object, object]:
    return (body.get("errorCode"), body.get("message")) if isinstance(body, dict) else (None, None)


async def _call(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> Any:
    return (await _answer(client, method, url, **kwargs))[0]


async def _answer(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    during_login: bool = False,
    **kwargs: Any,
) -> tuple[Any, Answer]:
    try:
        response = await client.request(method, url, headers=headers, **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("Arrow", exc) from None
    body = json_or_none(response)
    answer = Answer("arrow", response, body, _read)
    status = body.get("status") if isinstance(body, dict) else None
    if response.is_success and status == "success":
        return body.get("data"), answer

    body = body if isinstance(body, dict) else {}
    message = safe_message(body.get("message"))
    code = response.status_code
    if code == 401 and not during_login:
        raise SessionExpired("Your Arrow session has expired. Log in again.", reply=answer.reply)
    if code == 429:
        raise RateLimited(
            "Arrow is rate limiting requests. Wait a few seconds and try again.", reply=answer.reply
        )
    if code >= 500:
        raise BrokerUnreachable(
            message or "Arrow had a problem handling the request. Try again.", body=body, reply=answer.reply
        )
    if response.is_success and status != "failure":
        raise UnreadableAnswer(
            "Arrow sent an answer Volrix couldn't read. Try again.", body=body, reply=answer.reply
        )
    if code == 403:
        raise _Forbidden(message or "Arrow refused the request (HTTP 403).", body=body, reply=answer.reply)
    raise BrokerError(message or f"Arrow rejected the request (HTTP {code}).", body=body, reply=answer.reply)
