from __future__ import annotations

import asyncio
import os
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from core.catalog.instruments import INSTRUMENTS_FILE, current_dir, symbols_file
from core.trading.orders import Status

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
    safe_message,
    totp_now,
    transport_failure,
)
from ..shared.funds import ALL, Funds, FundsRow, first, section
from ..shared.history import HISTORY, HistoryItem, Row, borrowed, history_client, ordered, pace, spans
from ..shared.orders import OrderSpec, text, to_price
from ..shared.quotes import Pacer, QuoteItem, paced_prices, positive
from . import api, history
from .orders import CANCEL, ORDERS, PLACE, cancel_request, normalise, request, rows

LOGIN = "login/1.0/tradeApiLogin"
VALIDATE = "login/1.0/tradeApiValidate"
LIMITS = "quick/user/limits"
LIMITS_QUERY = {"seg": "ALL", "exch": "ALL", "prod": "ALL"}

STATES: dict[Status, OrderState] = {
    Status.PENDING: "pending",
    Status.EXECUTED: "filled",
    Status.CANCELLED: "cancelled",
    Status.REJECTED: "rejected",
}

TOTP_HINT = (
    " Check the access token, mobile number, UCC and the TOTP key (the setup key, not a 6-digit code), "
    "that TOTP is registered for the Trade API, and that this server's clock is right."
)
TOTP_NOT_REGISTERED = "10508"
REGISTER_HINT = (
    " In the Neo app or web open More > Trade API, register TOTP and finish by entering the code it asks for. "
    "Then save the new setup key as the TOTP key here. Also check that the mobile number and UCC belong to "
    "the same account."
)
PIN_HINT = " Check the MPIN in the account settings."
FUNDS_NOTE = (
    "Kotak Neo's docs don't say which limits field is cash: Volrix shows CollateralValue as cash and "
    "Collateral as the pledged-securities margin, as reported from a live account "
    "(available = cash + collateral - used). Not yet checked by Volrix."
)


class Kotak:
    spec = BrokerSpec(
        id="kotak",
        name="Kotak Neo",
        fields=(
            CredentialField(
                "access_token",
                "Access token",
                "app",
                help=(
                    "The token from Neo app or web: More > Trade API > API Dashboard > your application. "
                    "Resetting it there ends every session."
                ),
            ),
            CredentialField(
                "ucc",
                "UCC (client code)",
                "app",
                secret=False,
                help="Your Kotak Neo client code, shown on your profile in the Neo app.",
                placeholder="AB123",
            ),
            CredentialField(
                "phone",
                "Mobile number",
                "app",
                secret=False,
                help="The 10-digit mobile number registered with Kotak Securities.",
                placeholder="9876543210",
            ),
            CredentialField("mpin", "MPIN", "app", help="The 6-digit MPIN you log in to Neo with."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "app",
                help=(
                    "The setup key shown when you registered TOTP in the Trade API dashboard (the text "
                    "behind the QR code, not a 6-digit code)."
                ),
            ),
        ),
        console_url="https://www.kotakneo.com/platform/kotak-neo-trade-api/",
        console_help=(
            "Kotak Neo has no redirect login: Volrix logs in with your access token, mobile number, UCC, a "
            "TOTP code and your MPIN through Kotak's Trade API. In the Neo app or web open More > Trade API, "
            "create an application to get the access token, register TOTP, and register this server's "
            "public IP as the account's static IP: Kotak only takes orders from it, and only from a session "
            "created on it."
        ),
        redirect_help="Kotak Neo has no redirect login; Volrix logs in through the Trade API's TOTP login.",
        auto_login_help=(
            "Volrix logs in every trading day at the time below with a TOTP code and your MPIN. Kotak doesn't "
            "document how long a session lasts; Volrix treats it as ending at midnight IST and logs in again "
            "if Kotak ends it sooner."
        ),
        default_test_symbol="IDEA",
        redirect_login=False,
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
        self._scrips: dict[tuple[str, str, str], tuple[str, str]] = {}

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=api.TIMEOUT)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        token = (credentials.get("access_token") or "").strip()
        phone = api.phone_number(credentials.get("phone"))
        ucc = (credentials.get("ucc") or "").strip()
        mpin = (credentials.get("mpin") or "").strip()
        if not token or not phone or not ucc or not mpin or not credentials.get("totp_secret"):
            raise BrokerError(
                "Logging in to Kotak Neo needs your access token, mobile number, UCC, MPIN and TOTP key. "
                "Add them with Edit details."
            )
        base = {"Authorization": token, "neo-fin-key": api.FIN_KEY}
        async with self._client() as client:
            view, view_answer = await _login_step(
                client,
                LOGIN,
                "TOTP login",
                base,
                {"mobileNumber": f"+91{phone}", "ucc": ucc, "totp": totp_now(credentials["totp_secret"])},
                TOTP_HINT,
            )
            if not view.get("token") or not view.get("sid"):
                raise BrokerError(
                    "Kotak Neo didn't return a login token at the TOTP login step. Try again.",
                    reply=view_answer.reply,
                )
            trade, trade_answer = await _login_step(
                client,
                VALIDATE,
                "MPIN",
                {**base, "sid": view["sid"], "Auth": view["token"]},
                {"mpin": mpin},
                PIN_HINT,
            )
        base_url = api.base_url(trade.get("baseUrl"))
        if not trade.get("token") or not trade.get("sid") or not base_url:
            raise BrokerError(
                "Kotak Neo didn't return a trading session at the MPIN step. Try again.",
                reply=trade_answer.reply,
            )
        session = Session(
            trade["token"],
            api.session_expiry(datetime.now(UTC)),
            client_id=text(trade.get("ucc")) or ucc,
            user_name=safe_message(trade.get("greetingName"), 100),
            extra={"sid": trade["sid"], "base_url": base_url, **_feed_extra(trade)},
        )
        try:
            await self.limits(credentials, session)
        except SessionExpired as exc:
            raise BrokerError(
                "Kotak Neo issued a session but then refused it. Try logging in again.", reply=exc.reply
            ) from None
        except BrokerError:
            pass
        return session

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        await self.limits(credentials, session)
        return {
            "client_id": session.client_id or text(credentials.get("ucc")),
            "user_name": session.user_name,
        }

    async def limits(self, credentials: dict[str, str], session: Session) -> dict[str, Any]:
        async with self._client() as client:
            body = await api.call(client, "POST", LIMITS, credentials, session, data=api.jdata(LIMITS_QUERY))
        return section(body)

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        limits = await self.limits(credentials, session)
        available, used = first(limits, "Net"), first(limits, "MarginUsed")
        if available is None and used is None:
            raise BrokerError("Kotak Neo didn't return the account's limits.")
        row = FundsRow(
            ALL,
            available_margin=available,
            used_margin=used,
            cash=first(limits, "CollateralValue"),
            collateral=first(limits, "Collateral"),
        )
        return Funds((row,), note=FUNDS_NOTE)

    def instrument_headers(self, credentials: dict[str, str], session: Session) -> dict[str, str]:
        return api.quote_headers(credentials)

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
        history.neosymbol(item)
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            for first, last in spans(start, end, HISTORY["kotak"].max_days):
                await pace(pacer)
                body = await history.get(client, credentials, session, history.params(item, first, last))
                rows.extend(history.parse(body))
        return ordered(rows, start, end, until)

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        return await paced_prices("kotak", items, lambda chunk: self._ltp(credentials, session, chunk), pacer)

    async def _ltp(self, credentials: dict[str, str], session: Session, items) -> dict[str, Decimal]:
        named = {
            (item.exchange.lower(), str(item.broker_token)): item.key
            for item in items
            if item.exchange and item.broker_token
        }
        if not named:
            return {}
        queries = [f"{exchange}|{token}" for exchange, token in named]
        wanted = {(exchange, token.lower()): key for (exchange, token), key in named.items()}
        async with self._client() as client:
            rows = await api.quotes(client, credentials, session, queries, "ltp")
        prices = {}
        for row in rows:
            ident = (text(row.get("exchange")).lower(), text(row.get("exchange_token")).lower())
            key = wanted.get(ident)
            if key is None:
                same = [k for (_, t), k in wanted.items() if t == ident[1]]
                key = same[0] if len(same) == 1 else None
            price = positive(row.get("ltp"))
            if key is not None and price is not None:
                prices[key] = price
        return prices

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        _, token = await self.scrip(exchange, symbol)
        segment = f"{exchange.lower()}_cm"
        async with self._client() as client:
            found = await api.quotes(client, credentials, session, [f"{segment}|{token}"], "ltp")
        row = next((r for r in found if text(r.get("exchange_token")) == token), found[0] if found else {})
        price = to_price(row.get("ltp"))
        if price is None:
            raise BrokerError(f"Kotak Neo has no last price for {symbol} on {exchange}.")
        return price

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        trading_symbol, token = await self.scrip(order.exchange, order.symbol)
        spec = OrderSpec(
            client_id=order.tag,
            segment=f"{order.exchange.upper()}_EQ",
            exchange=f"{order.exchange.lower()}_cm",
            symbol=trading_symbol,
            token=token,
            side="BUY",
            quantity=order.quantity,
            order_type="LIMIT",
            product="DELIVERY",
            price=order.price,
            after_market=order.after_market,
        )
        async with self._client() as client:
            body, answer = await api.send(
                client, "POST", PLACE, credentials, session, data=api.jdata(request(spec))
            )
        order_id = text(body.get("nOrdNo")) if isinstance(body, dict) else None
        if not order_id:
            raise BrokerError(
                "Kotak Neo accepted the request but returned no order number. Check your Kotak Neo order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def _book_row(
        self, credentials: dict[str, str], session: Session, order_id: str
    ) -> dict[str, Any] | None:
        async with self._client() as client:
            body = await api.call(client, "GET", ORDERS, credentials, session)
        return next((row for row in rows(body) if text(row.get("nOrdNo")) == str(order_id)), None)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        row = await self._book_row(credentials, session, order_id)
        if row is None:
            return OrderResult(order_id, "pending", "SUBMITTED")
        found = normalise(row)
        return OrderResult(
            order_id=order_id,
            state=STATES[found.status],
            broker_status=(found.broker_status or "")[:64] or None,
            exchange_order_id=found.exchange_order_id,
            message=found.message,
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
        symbol = None
        if after_market:
            row = await self._book_row(credentials, session, order_id)
            symbol = text(row.get("trdSym")) if row else None
        body = cancel_request(order_id, after_market=after_market, symbol=symbol)
        async with self._client() as client:
            await api.call(client, "POST", CANCEL, credentials, session, data=api.jdata(body))
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def scrip(self, exchange: str, symbol: str) -> tuple[str, str]:
        return await asyncio.to_thread(self._scrip, exchange.upper(), symbol.upper())

    def _scrip(self, exchange: str, symbol: str) -> tuple[str, str]:
        folder = current_dir(self._data_dir or os.environ.get("DATA_DIR", "data"))
        path = folder / symbols_file("kotak") if folder else None
        if path is None or not path.is_file():
            raise BrokerError(
                "Kotak Neo's instrument list isn't downloaded yet. Log in, refresh the instrument lists on "
                "the Instruments page, then try again."
            )
        cached = self._scrips.get((folder.name, exchange, symbol))
        if cached:
            return cached
        import duckdb

        con = duckdb.connect()
        try:
            row = con.execute(
                """
                SELECT s.symbol, s.token FROM read_parquet(?) s JOIN read_parquet(?) i USING (key)
                WHERE i.segment = ? AND upper(s.symbol) IN (?, ? || '-EQ')
                ORDER BY upper(s.symbol) = ? || '-EQ' DESC, s.key LIMIT 1
                """,
                [str(path), str(folder / INSTRUMENTS_FILE), f"{exchange}_EQ", symbol, symbol, symbol],
            ).fetchone()
        finally:
            con.close()
        if not row or not row[0] or not row[1]:
            raise BrokerError(f"Kotak Neo's instrument list has no {symbol} on {exchange}.")
        found = (str(row[0]), str(row[1]))
        self._scrips[(folder.name, exchange, symbol)] = found
        return found


async def _login_step(
    client: httpx.AsyncClient,
    path: str,
    step: str,
    headers: dict[str, str],
    body: dict[str, Any],
    hint: str,
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await client.post(
            f"{api.LOGIN_HOST}/{path}",
            headers={"Accept": "application/json", "Content-Type": "application/json", **headers},
            json=body,
        )
    except httpx.TransportError as exc:
        raise transport_failure("Kotak Neo", exc) from None
    answer = api.answer_of(response)
    data = answer.body
    found = data.get("data") if isinstance(data, dict) else None
    if response.is_success and isinstance(found, dict) and found.get("token"):
        return found, answer
    message = api.error_text(data)
    if response.status_code == 429:
        raise RateLimited(
            "Kotak Neo is rate limiting logins. Wait a minute and try again.", reply=answer.reply
        )
    said = f" Kotak Neo said: {message}" if message else f" (HTTP {response.status_code})"
    if str(api.error_code(data)) == TOTP_NOT_REGISTERED:
        # Kotak sends this with HTTP 424, but trying again can't fix it.
        raise BrokerError(f"Kotak Neo refused the {step} step.{said}{REGISTER_HINT}", reply=answer.reply)
    if response.status_code >= 500 or response.status_code == 424:
        raise BrokerUnreachable(
            f"Kotak Neo's login service had a problem at the {step} step.{said} Try again.",
            reply=answer.reply,
        )
    raise BrokerError(f"Kotak Neo refused the {step} step.{said}{hint}", reply=answer.reply)


def feed_url(value: str | None) -> str | None:
    try:
        parts = urlsplit((value or "").strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("wss", "https") or not host.endswith(api.HOST_SUFFIX):
        return None
    if parts.username or parts.password:
        return None
    return urlunsplit(("wss", host + (f":{port}" if port else ""), parts.path, parts.query, ""))


def _feed_extra(trade: dict) -> dict[str, str]:
    extra = {}
    feed = feed_url(text(trade.get("feedUrl")))
    center = text(trade.get("dataCenter"))
    if feed:
        extra["feed_url"] = feed
    if center and center.isalnum() and len(center) <= 16:
        extra["data_center"] = center
    return extra
