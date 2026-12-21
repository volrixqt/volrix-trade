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
from ..shared.funds import EQUITY, Funds, FundsRow, amount, first, total
from ..shared.history import (
    HistoryItem,
    Row,
    borrowed,
    chunk_days,
    history_client,
    ordered,
    pace,
    spans,
)
from ..shared.quotes import Pacer, QuoteItem, paced_prices, positive
from . import history

API = "https://Openapi.5paisa.com/VendorsAPI/Service1.svc"
OAUTH = "https://dev-openapi.5paisa.com/WebVendorLogin/VLogin/Index"
TIMEOUT = httpx.Timeout(20.0)
EXCHANGES = {"NSE": "N", "BSE": "B"}

STATES: dict[str, OrderState] = {
    "fully executed": "filled",
    "cancelled": "cancelled",
    "ah cancelled": "cancelled",
    "rejected by 5p": "rejected",
    "rejected by exch": "rejected",
}


class FivePaisa:
    spec = BrokerSpec(
        id="fivepaisa",
        name="5paisa",
        fields=(
            CredentialField(
                "user_key",
                "API key",
                "app",
                secret=False,
                help="Shown as User Key on 5paisa's API page. About 32 characters; not the User ID.",
            ),
            CredentialField("encryption_key", "Encryption key", "app"),
            CredentialField(
                "user_id", "User ID", "app", secret=False, help="The API user ID, not your client code."
            ),
            CredentialField(
                "client_code", "Client code", "app", secret=False, help="Your 5paisa trading account code."
            ),
            CredentialField("pin", "MPIN", "auto_login", help="The PIN you use to log in to 5paisa."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "auto_login",
                help="The setup key shown when you enabled TOTP for 5paisa (not the 6-digit code).",
            ),
        ),
        console_url="https://xstream.5paisa.com",
        console_help="Get these from the API section of your 5paisa Xstream account.",
        redirect_help="Set this as the redirect (response) URL of your 5paisa API app.",
        auto_login_help=(
            "Volrix logs in with your client code, MPIN and a TOTP code, using 5paisa's TOTP login API. "
            "Enable TOTP for your 5paisa account first."
        ),
        default_test_symbol="IDEA",
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=TIMEOUT)

    def login_url(self, credentials: dict[str, str], state: str, redirect_url: str) -> str:
        return (
            OAUTH
            + "?"
            + urlencode({"VendorKey": credentials["user_key"], "ResponseURL": redirect_url, "State": state})
        )

    async def complete_login(
        self, credentials: dict[str, str], params: dict[str, str], redirect_url: str = ""
    ) -> Session:
        token = params.get("RequestToken") or params.get("requesttoken")
        if not token:
            raise BrokerError("5paisa login was cancelled or didn't finish. Try logging in again.")
        return await self._exchange(credentials, token)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/TOTPLogin",
                {
                    "head": {"Key": credentials["user_key"]},
                    "body": {
                        "Email_ID": credentials["client_code"],
                        "TOTP": totp_now(credentials["totp_secret"]),
                        "PIN": credentials["pin"],
                    },
                },
            )
        token = body.get("RequestToken")
        if not token:
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa didn't accept the client code, MPIN or TOTP.",
                reply=answer.reply,
            )
        return await self._exchange(credentials, token)

    async def _exchange(self, credentials: dict[str, str], request_token: str) -> Session:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/GetAccessToken",
                {
                    "head": {"Key": credentials["user_key"]},
                    "body": {
                        "RequestToken": request_token,
                        "EncryKey": credentials["encryption_key"],
                        "UserId": credentials["user_id"],
                    },
                },
            )
        token = body.get("AccessToken")
        if not token:
            raise BrokerError(
                safe_message(body.get("Message"))
                or "5paisa didn't return an access token. Check the API key, encryption key and user ID.",
                reply=answer.reply,
            )
        return Session(
            access_token=token,
            expires_at=next_ist(time(23, 59), now=datetime.now(UTC)),
            client_id=body.get("ClientCode") or credentials.get("client_code"),
            user_name=body.get("ClientName"),
        )

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        await self._order_book(credentials, session)
        return {"client_id": session.client_id, "user_name": session.user_name}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V4/Margin",
                _payload(credentials, {"ClientCode": credentials["client_code"]}),
                session=session,
            )
        if body.get("Status") not in (0, "0", None):
            message = safe_message(body.get("Message"))
            raise BrokerError(
                message or "5paisa didn't return the account's margin.", body=body, reply=answer.reply
            )
        margins = body.get("EquityMargin")
        row = next((row for row in margins if isinstance(row, dict)), {}) if isinstance(margins, list) else {}
        if not row:
            raise BrokerError("5paisa didn't return the account's margin.", body=body, reply=answer.reply)
        return Funds(
            (
                FundsRow(
                    EQUITY,
                    available_margin=amount(row.get("NetAvailableMargin")),
                    used_margin=first(row, "MarginBlockedForOpenPositionAndPendingOrders", "MarginUtilized"),
                    cash=amount(row.get("Ledgerbalance")),
                    collateral=total(
                        row.get("CollateralValueAfterHairCut"), row.get("MFCollateralValueAfterHaircut")
                    ),
                ),
            )
        )

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/MarketSnapshot",
                _payload(
                    credentials,
                    {
                        "ClientCode": credentials["client_code"],
                        "Data": [
                            {
                                "Exchange": _exchange(exchange),
                                "ExchangeType": "C",
                                "ScripData": f"{symbol}_EQ",
                            }
                        ],
                    },
                ),
                session=session,
            )
        rows = body.get("Data") or []
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        price = row.get("LastTradedPrice") or row.get("LastRate")
        if not price:
            raise BrokerError(f"5paisa doesn't know the symbol {symbol} on {exchange}.", reply=answer.reply)
        return Decimal(str(price))

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices(
            "fivepaisa", items, lambda chunk: self._snapshot(credentials, session, chunk), pacer
        )

    async def _snapshot(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        wanted: dict[tuple[str, str, str], str] = {}
        data = []
        for item in items:
            if not item.exchange or not item.broker_token:
                continue
            kind = "C" if item.segment.endswith(("_EQ", "_INDEX")) else "D"
            wanted[(item.exchange, kind, str(item.broker_token))] = item.key
            data.append(
                {"Exchange": item.exchange, "ExchangeType": kind, "ScripCode": str(item.broker_token)}
            )
        if not data:
            return {}
        async with self._client() as client:
            body = await _post(
                client,
                "/MarketSnapshot",
                _payload(credentials, {"ClientCode": credentials["client_code"], "Data": data}),
                session=session,
            )
        rows = body.get("Data")
        prices = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            exchange = row.get("Exchange") or row.get("Exch") or ""
            kind = row.get("ExchangeType") or row.get("ExchType") or ""
            code = row.get("ScripCode") or row.get("Token") or ""
            key = wanted.get((str(exchange), str(kind), str(code)))
            price = positive(row.get("LastTradedPrice") or row.get("LastRate"))
            if key is not None and price is not None:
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
        url = history.url(item, daily)
        headers = {
            "Authorization": f"bearer {session.access_token}",
            "x-clientcode": credentials["client_code"],
            "x-auth-token": session.access_token,
            "Ocp-Apim-Subscription-Key": credentials["user_key"],
        }
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            for first, last in spans(start, end, chunk_days("fivepaisa", daily)):
                await pace(pacer)
                body, answer = await _get(client, url, params=history.params(first, last), headers=headers)
                rows.extend(history.parse(body, answer))
        return ordered(rows, start, end, until)

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V1/PlaceOrderRequest",
                _payload(
                    credentials,
                    {
                        "Exchange": _exchange(order.exchange),
                        "ExchangeType": "C",
                        "ScripData": f"{order.symbol}_EQ",
                        "Price": float(order.price),
                        "StopLossPrice": 0,
                        "OrderType": "B",
                        "Qty": order.quantity,
                        "DisQty": 0,
                        "IsIntraday": False,
                        "AHPlaced": "Y" if order.after_market else "N",
                        "RemoteOrderID": order.tag,
                    },
                ),
                session=session,
            )
        if body.get("Status") not in (0, "0"):
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa rejected the order.", reply=answer.reply
            )
        order_id = str(body.get("BrokerOrderID") or "")
        if not order_id or order_id == "0":
            raise BrokerError(
                "5paisa accepted the request but returned no order ID. Check your 5paisa order book.",
                reply=answer.reply,
            )
        result = await self.order_status(credentials, session, order_id, after_market=order.after_market)
        exchange_id = result.exchange_order_id or _exchange_id(body.get("ExchOrderID"))
        return OrderResult(order_id, result.state, result.broker_status, exchange_id, result.message)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        for row in await self._order_book(credentials, session):
            if str(row.get("BrokerOrderId")) == order_id:
                status = str(row.get("OrderStatus") or "")
                state = STATES.get(status.lower(), "pending" if status else "unknown")
                return OrderResult(
                    order_id=order_id,
                    state=state,
                    broker_status=status or None,
                    exchange_order_id=_exchange_id(row.get("ExchOrderID")),
                    message=safe_message(row.get("Reason")),
                )
        return OrderResult(order_id, "unknown", None, None, "Not in today's 5paisa order book yet.")

    async def cancel_order(
        self,
        credentials: dict[str, str],
        session: Session,
        order_id: str,
        *,
        after_market: bool,
        exchange_order_id: str | None = None,
    ) -> OrderResult:
        current = await self.order_status(credentials, session, order_id, after_market=after_market)
        exchange_id = current.exchange_order_id or exchange_order_id
        if not exchange_id:
            raise BrokerError(
                "5paisa hasn't sent this order to the exchange yet, so it can't be cancelled through "
                "the API. Cancel it in the 5paisa app, or try again after the market opens."
            )
        async with self._client() as client:
            body, answer = await _answer(
                client,
                "/V1/CancelOrderRequest",
                _payload(credentials, {"ExchOrderID": exchange_id}),
                session=session,
            )
        if body.get("Status") not in (0, "0"):
            raise BrokerError(
                safe_message(body.get("Message")) or "5paisa couldn't cancel the order.", reply=answer.reply
            )
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def _order_book(self, credentials: dict[str, str], session: Session) -> list[dict[str, Any]]:
        async with self._client() as client:
            body = await _post(
                client,
                "/V4/OrderBook",
                _payload(credentials, {"ClientCode": credentials["client_code"]}),
                session=session,
            )
        rows = body.get("OrderBookDetail")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _payload(credentials: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    return {"head": {"key": credentials["user_key"]}, "body": body}


def _exchange(exchange: str) -> str:
    try:
        return EXCHANGES[exchange]
    except KeyError:
        raise BrokerError(f"5paisa test orders support NSE and BSE, not {exchange}.") from None


def _exchange_id(value: object) -> str | None:
    text = str(value or "").strip()
    return None if text in {"", "0"} else text


def _read(data: Any) -> tuple[object, object]:
    if not isinstance(data, dict):
        return None, None
    head = data.get("head") if isinstance(data.get("head"), dict) else {}
    body = data.get("body") if isinstance(data.get("body"), dict) else {}
    description = head.get("statusDescription") or head.get("StatusDescription")
    if body:
        return body.get("Status"), body.get("Message") or description
    if head:
        return head.get("status") or head.get("Status"), description
    return data.get("statusCode"), data.get("message") or data.get("Message") or data.get("status")


async def _get(client: httpx.AsyncClient, url: str, **kwargs: Any) -> tuple[dict[str, Any], Answer]:
    try:
        response = await client.get(url, **kwargs)
    except httpx.TransportError as exc:
        raise transport_failure("5paisa", exc) from None
    return _checked(response)


async def _post(
    client: httpx.AsyncClient, path: str, payload: dict[str, Any], *, session: Session | None = None
) -> dict[str, Any]:
    body, _ = await _answer(client, path, payload, session=session)
    return body


async def _answer(
    client: httpx.AsyncClient, path: str, payload: dict[str, Any], *, session: Session | None = None
) -> tuple[dict[str, Any], Answer]:
    headers = {"Content-Type": "application/json"}
    if session:
        headers["Authorization"] = f"bearer {session.access_token}"
    try:
        response = await client.post(API + path, json=payload, headers=headers)
    except httpx.TransportError as exc:
        raise transport_failure("5paisa", exc) from None
    data, answer = _checked(response)
    body = data.get("body")
    head = data.get("head") if isinstance(data.get("head"), dict) else {}
    if not isinstance(body, dict):
        description = safe_message(head.get("statusDescription") or head.get("StatusDescription"))
        if description is None and response.is_success:
            raise UnreadableAnswer("5paisa sent an answer Volrix couldn't read.", reply=answer.reply)
        raise BrokerError(
            description or "5paisa rejected the request. Check the API key.", reply=answer.reply
        )
    if body.get("Status") in (9, "9"):
        raise SessionExpired("Your 5paisa session has expired. Log in again.", reply=answer.reply)
    return body, answer


def _checked(response: httpx.Response) -> tuple[dict[str, Any], Answer]:
    data = json_or_none(response)
    answer = Answer("fivepaisa", response, data, _read)
    if response.status_code == 401:
        raise SessionExpired("Your 5paisa session has expired. Log in again.", reply=answer.reply)
    if response.status_code == 429:
        raise RateLimited(
            "5paisa is rate limiting requests. Wait a few seconds and try again.", reply=answer.reply
        )
    if response.status_code >= 500:
        raise BrokerUnreachable("5paisa had a problem handling the request. Try again.", reply=answer.reply)
    if not isinstance(data, dict):
        if response.is_success:
            raise UnreadableAnswer("5paisa sent an answer Volrix couldn't read.", reply=answer.reply)
        raise BrokerError(
            f"5paisa returned an unexpected response (HTTP {response.status_code}).", reply=answer.reply
        )
    return data, answer
