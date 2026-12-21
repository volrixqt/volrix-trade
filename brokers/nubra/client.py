from __future__ import annotations

import asyncio
import base64
import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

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
    RouteError,
    Session,
    SessionExpired,
    TestOrderRequest,
    totp_now,
    transport_failure,
)
from ..shared.funds import ALL, Funds, FundsRow, first, section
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
from ..shared.orders import OrderSpec, text
from ..shared.quotes import Pacer, QuoteItem, paced_prices, positive
from . import api, history
from .orders import CANCEL, CREATE, ORDERS, book_rows, cancel_request, created, normalise, request

FUNDS = "sentinel/portfolio/user_funds_and_margin"
IP_CHECK = "ipaddress/validate"
SESSION_LIFETIME = timedelta(hours=7)
AUTH_LIFETIME = timedelta(hours=24)
EXPIRY_MARGIN = timedelta(minutes=5)

STATES: dict[Status, OrderState] = {
    Status.PENDING: "pending",
    Status.EXECUTED: "filled",
    Status.CANCELLED: "cancelled",
    Status.REJECTED: "rejected",
}

TOTP_HINT = (
    " Check the mobile number and the TOTP key (the setup key, not a 6-digit code), that TOTP is "
    "turned on for your Nubra account, and that this server's clock is right."
)
PIN_HINT = " Check the MPIN in the account settings."


class Nubra:
    spec = BrokerSpec(
        id="nubra",
        name="Nubra",
        fields=(
            CredentialField(
                "phone",
                "Mobile number",
                "app",
                secret=False,
                help="The 10-digit mobile number registered with Nubra, the one you log in with.",
                placeholder="9876543210",
            ),
            CredentialField("mpin", "MPIN", "app", help="The PIN you enter after the OTP or TOTP."),
            CredentialField(
                "totp_secret",
                "TOTP key",
                "app",
                help="The setup key shown when you turned on TOTP for your Nubra account (not the 6-digit code).",
            ),
        ),
        console_url="https://nubra.io/products/api/docs/rest-api-v3/authentication.html",
        console_help=(
            "Nubra has no API app or browser login: Volrix logs in with your mobile number, a TOTP code "
            "and your MPIN through Nubra's API. Turn on TOTP for your Nubra account first, and ask Nubra to "
            "map the account to OMS V3 (the order API Volrix uses). Register this server's public IP as "
            "the account's static IP: Nubra only takes orders from it."
        ),
        redirect_help="Nubra has no redirect login; Volrix logs in through Nubra's TOTP login API.",
        auto_login_help=(
            "Volrix logs in every trading day at the time below with your mobile number, a TOTP code and "
            "your MPIN. Nubra sessions last 7 hours: Volrix renews the session with your MPIN before it "
            "ends, for the rest of the day, and logs in again with a TOTP code if Nubra refuses the renewal."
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
        self._ref_ids: dict[tuple[str, str, str], str] = {}

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=api.TIMEOUT)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        phone = api.phone_number(credentials.get("phone"))
        mpin = (credentials.get("mpin") or "").strip()
        if not phone or not mpin or not credentials.get("totp_secret"):
            raise BrokerError(
                "Logging in to Nubra needs your mobile number, MPIN and TOTP key. Add them with Edit details."
            )
        device = api.device_id(credentials)
        now = datetime.now(UTC)
        async with self._client() as client:
            login, login_answer = await _login_step(
                client,
                "/totp/login",
                "TOTP login",
                {"x-device-id": device},
                {"phone": phone, "totp": int(totp_now(credentials["totp_secret"])), "otp": ""},
                TOTP_HINT,
            )
            auth_token = _token(login, "auth_token")
            if not auth_token:
                raise BrokerError(
                    "Nubra didn't return a login token at the TOTP login step. Try again.",
                    reply=login_answer.reply,
                )
            token = await _verify_pin(client, device, auth_token, mpin)
        session = Session(
            token,
            session_expiry(token, now),
            extra={"device_id": device},
            refresh_token=auth_token,
            refresh_expires_at=session_expiry(auth_token, now, AUTH_LIFETIME),
        )
        try:
            return await self._checked(credentials, session)
        except SessionExpired as exc:
            raise _refused(exc) from None

    async def renew_session(self, credentials: dict[str, str], session: Session) -> Session:
        mpin = (credentials.get("mpin") or "").strip()
        auth_token = session.refresh_token
        now = datetime.now(UTC)
        usable = session.refresh_expires_at is None or session.refresh_expires_at > max(
            now + EXPIRY_MARGIN, session.expires_at
        )
        if auth_token and mpin and usable:
            device = api.device_id(credentials, session)
            try:
                async with self._client() as client:
                    token = await _verify_pin(client, device, auth_token, mpin, renewing=True)
                expires = session_expiry(token, now)
                if session.refresh_expires_at is not None:
                    expires = min(expires, session.refresh_expires_at)
                return await self._checked(
                    credentials,
                    Session(
                        token,
                        expires,
                        client_id=session.client_id,
                        user_name=session.user_name,
                        extra={**session.extra, "device_id": device},
                        refresh_token=auth_token,
                        refresh_expires_at=session.refresh_expires_at,
                    ),
                )
            except SessionExpired:
                pass
        return await self.auto_login(credentials)

    async def _checked(self, credentials: dict[str, str], session: Session) -> Session:
        try:
            profile = await self.verify(credentials, session)
        except SessionExpired:
            raise
        except BrokerError:
            profile = {"client_id": session.client_id, "notice": await self.ip_notice(credentials, session)}
        return replace(
            session,
            client_id=profile.get("client_id") or session.client_id,
            notice=profile.get("notice"),
        )

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            body = await api.call(client, "GET", FUNDS, credentials, session)
        funds = body.get("portFundsAndMargin") if isinstance(body, dict) else None
        client_id = text(funds.get("clientCode")) if isinstance(funds, dict) else None
        return {
            "client_id": client_id,
            "user_name": None,
            "notice": await self.ip_notice(credentials, session),
        }

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            body = await api.call(client, "GET", FUNDS, credentials, session)
        funds = section(section(body).get("portFundsAndMargin"))
        if not funds:
            raise BrokerError("Nubra didn't return the account's funds.")

        def rupees(*keys: str) -> Decimal | None:
            number = first(funds, *keys)
            return None if number is None else number / 100

        opening = rupees("startOfDayFunds")
        cash = None
        if opening is not None:
            cash = opening + (rupees("payInCredit") or 0) - (rupees("payOutDebit") or 0)
        return Funds(
            (
                FundsRow(
                    ALL,
                    available_margin=rupees("netMarginAvailable"),
                    used_margin=rupees("totalMarginBlocked"),
                    cash=cash,
                    collateral=rupees("totalCollateral"),
                ),
            )
        )

    async def ip_notice(self, credentials: dict[str, str], session: Session) -> str | None:
        async with self._client() as client:
            try:
                body = await api.call(client, "GET", IP_CHECK, credentials, session)
            except SessionExpired:
                raise
            except (RateLimited, BrokerUnreachable):
                return None
            except BrokerError as exc:
                if exc.status >= 500 or not exc.body:
                    return None
                return (
                    f"Nubra couldn't confirm this server's static IP ({exc.message}). Register this "
                    "server's public IP with Nubra; it only takes orders from a registered IP."
                )
        return ip_mismatch(body)

    def instrument_headers(self, credentials: dict[str, str], session: Session) -> dict[str, str]:
        return api.headers(credentials, session)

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
            for first, last in spans(start, end, chunk_days("nubra", daily)):
                await pace(pacer)
                body = await api.call(
                    client,
                    "POST",
                    history.PATH,
                    credentials,
                    session,
                    json=history.query(item, first, last, oi, until if last == end else None, daily),
                )
                rows.extend(history.parse(body, item, oi))
        return ordered(rows, start, end, until)

    async def last_prices(
        self,
        credentials: dict[str, str],
        session: Session,
        items: list[QuoteItem],
        pacer: Pacer | None = None,
    ) -> dict[str, Decimal]:
        async with self._client() as client:
            return await paced_prices(
                "nubra", items, lambda chunk: self._prices(client, credentials, session, chunk), pacer
            )

    async def _prices(
        self, client: httpx.AsyncClient, credentials: dict[str, str], session: Session, items
    ) -> dict[str, Decimal]:
        prices = {}
        for item in items:
            index = item.segment.endswith("_INDEX")
            name = str(item.broker_token or "")
            if not name or (index and (not item.exchange or " " in name)):
                continue
            if index:
                path, params = f"optionchains/{name.upper()}/price", {"exchange": item.exchange.upper()}
            else:
                path, params = f"orderbooks/{name}", {"levels": 1}
            try:
                body = await api.call(client, "GET", path, credentials, session, params=params)
            except (SessionExpired, RateLimited, RouteError):
                raise
            except BrokerError as exc:
                if not exc.body:
                    raise
                continue
            if not isinstance(body, dict):
                continue
            book = body.get("orderBook")
            raw = book.get("ltp") if isinstance(book, dict) else body.get("price")
            paise = positive(raw)
            if paise is not None:
                prices[item.key] = paise / 100
        return prices

    async def last_price(
        self, credentials: dict[str, str], session: Session, exchange: str, symbol: str
    ) -> Decimal | None:
        async with self._client() as client:
            body = await api.call(
                client,
                "GET",
                f"optionchains/{symbol.upper()}/price",
                credentials,
                session,
                params={"exchange": exchange.upper()},
            )
        price = api.rupees(body.get("price")) if isinstance(body, dict) else None
        if price is None:
            raise BrokerError(f"Nubra has no last price for {symbol} on {exchange}.")
        return price

    async def place_test_order(
        self, credentials: dict[str, str], session: Session, order: TestOrderRequest
    ) -> OrderResult:
        ref_id = await self.ref_id(order.exchange, order.symbol)
        spec = OrderSpec(
            client_id=order.tag,
            segment=f"{order.exchange.upper()}_EQ",
            exchange=order.exchange.upper(),
            symbol=order.symbol,
            token=ref_id,
            side="BUY",
            quantity=order.quantity,
            order_type="LIMIT",
            product="DELIVERY",
            price=order.price,
            after_market=order.after_market,
        )
        async with self._client() as client:
            body, answer = await api.send(client, "POST", CREATE, credentials, session, json=request(spec))
        order_id = text(created(body).get("intentOrderId"))
        if not order_id:
            raise BrokerError(
                "Nubra accepted the request but returned no order ID. Check your Nubra order book.",
                reply=answer.reply,
            )
        return await self.order_status(credentials, session, order_id, after_market=order.after_market)

    async def order_status(
        self, credentials: dict[str, str], session: Session, order_id: str, *, after_market: bool
    ) -> OrderResult:
        async with self._client() as client:
            body = await api.call(
                client, "GET", ORDERS, credentials, session, params={"intentOrderId": order_id}
            )
        rows = [normalise(row, bucket) for bucket, row in book_rows(body)]
        found = next((row for row in rows if row.broker_order_id == str(order_id)), None)
        if found is None:
            return OrderResult(order_id, "pending", "SUBMITTED")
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
        async with self._client() as client:
            await api.call(client, "POST", CANCEL, credentials, session, json=cancel_request(order_id))
        return await self.order_status(credentials, session, order_id, after_market=after_market)

    async def ref_id(self, exchange: str, symbol: str) -> str:
        return await asyncio.to_thread(self._ref_id, exchange.upper(), symbol.upper())

    def _ref_id(self, exchange: str, symbol: str) -> str:
        folder = current_dir(self._data_dir or os.environ.get("DATA_DIR", "data"))
        path = folder / symbols_file("nubra") if folder else None
        if path is None or not path.is_file():
            raise BrokerError(
                "Nubra's instrument list isn't downloaded yet. Log in, refresh the instrument lists on the "
                "Instruments page, then try again."
            )
        cached = self._ref_ids.get((folder.name, exchange, symbol))
        if cached:
            return cached
        import duckdb

        con = duckdb.connect()
        try:
            row = con.execute(
                """
                SELECT s.token FROM read_parquet(?) s JOIN read_parquet(?) i USING (key)
                WHERE i.segment = ? AND upper(s.symbol) = ?
                ORDER BY i.series = 'EQ' DESC, s.key LIMIT 1
                """,
                [str(path), str(folder / INSTRUMENTS_FILE), f"{exchange}_EQ", symbol],
            ).fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            raise BrokerError(f"Nubra's instrument list has no {symbol} on {exchange}.")
        self._ref_ids[(folder.name, exchange, symbol)] = str(row[0])
        return str(row[0])


def session_expiry(token: str, now: datetime, lifetime: timedelta = SESSION_LIFETIME) -> datetime:
    limit = now + lifetime - EXPIRY_MARGIN
    exp = _claims(token).get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        stated = datetime.fromtimestamp(exp, UTC) - EXPIRY_MARGIN
        if now < stated < limit:
            return stated
    return limit


def _claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        claims = json.loads(payload)
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def ip_mismatch(body: Any) -> str | None:
    if not isinstance(body, dict) or body.get("is_matched") is not False:
        return None
    current = text(body.get("current_ip_address")) or "unknown"
    registered = [
        ip for ip in (text(body.get(k)) for k in ("primary_ip_address", "secondary_ip_address")) if ip
    ]
    listed = " and ".join(registered) if registered else "none"
    return (
        f"Nubra sees this server's IP as {current}, but the static IPs registered with Nubra are {listed}. "
        f"Nubra refuses orders from any other IP: register {current} with Nubra, or run Volrix from a "
        "registered IP."
    )


def _refused(exc: BrokerError) -> BrokerError:
    return BrokerError("Nubra issued a session but then refused it. Try logging in again.", reply=exc.reply)


def _token(body: Any, key: str) -> str | None:
    value = body.get(key) if isinstance(body, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


async def _verify_pin(
    client: httpx.AsyncClient, device: str, auth_token: str, mpin: str, *, renewing: bool = False
) -> str:
    pin, answer = await _login_step(
        client,
        "/verifypin",
        "MPIN",
        {"x-device-id": device, "Authorization": f"Bearer {auth_token}"},
        {"pin": mpin},
        PIN_HINT,
        renewing=renewing,
    )
    token = _token(pin, "session_token") or _token(pin.get("data"), "token")
    if not token:
        raise BrokerError(
            "Nubra didn't return a session token at the MPIN step. Try again.", reply=answer.reply
        )
    return token


async def _login_step(
    client: httpx.AsyncClient,
    path: str,
    step: str,
    headers: dict[str, str],
    body: dict[str, Any],
    hint: str,
    *,
    renewing: bool = False,
) -> tuple[dict[str, Any], Answer]:
    try:
        response = await client.post(
            f"{api.API}{path}", headers={"Accept": "application/json", **headers}, json=body
        )
    except httpx.TransportError as exc:
        raise transport_failure("Nubra", exc) from None
    answer = api.answer_of(response)
    data = answer.body
    if response.is_success:
        return (data if isinstance(data, dict) else {}), answer
    message = api.error_text(data)
    if renewing and response.status_code in api.SESSION_STATUSES:
        raise SessionExpired("Nubra refused the day's login token.", reply=answer.reply)
    if response.status_code == 429:
        raise RateLimited("Nubra is rate limiting logins. Wait a minute and try again.", reply=answer.reply)
    if response.status_code >= 500:
        raise BrokerUnreachable(
            f"Nubra's login service had a problem at the {step} step. Try again.", reply=answer.reply
        )
    said = f" Nubra said: {message}" if message else f" (HTTP {response.status_code})"
    raise BrokerError(f"Nubra refused the {step} step.{said}{hint}", reply=answer.reply)
