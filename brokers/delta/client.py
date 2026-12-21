from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from ..network.http import http_client
from ..network.route import Route
from ..shared.base import BrokerError, BrokerSpec, CredentialField, Session, SessionExpired
from ..shared.funds import Funds, FundsRow, amount, is_empty, total
from ..shared.orders import text
from . import api
from . import leverage as leverage_api

BALANCES = "/v2/wallet/balances"
PREFERENCES = "/v2/users/trading_preferences"
KEY_SESSION = timedelta(days=365)


class Delta:
    spec = BrokerSpec(
        id="delta",
        name="Delta Exchange",
        fields=(
            CredentialField(
                "api_key",
                "API key",
                "app",
                secret=False,
                help="From Delta Exchange India: Account → API Keys. Keys from Delta Global don't work here.",
            ),
            CredentialField("api_secret", "API secret", "app", help="Shown once, when you create the key."),
        ),
        console_url="https://www.delta.exchange/app/account/manageapikeys",
        console_help=(
            "On Delta Exchange India, open Account → API Keys and create a key with the Read Data and Trading "
            "permissions. Delta only lets a trading key be used from whitelisted IPs: add this server's public "
            "IP to the key. Delta signs every request with the key, so there is no browser login."
        ),
        redirect_help="Delta Exchange has no redirect login; Volrix signs each request with the API key.",
        auto_login_help=(
            "Delta API keys don't expire daily, so there is nothing to log in to: Volrix only checks that the "
            "key still works at the time below."
        ),
        default_test_symbol="BTCUSD",
        exchange="DELTA",
        redirect_login=False,
        test_orders=False,
    )

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def _client(self) -> httpx.AsyncClient:
        return http_client(self._transport, self.route, timeout=api.TIMEOUT)

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        if (
            not (credentials.get("api_key") or "").strip()
            or not (credentials.get("api_secret") or "").strip()
        ):
            raise BrokerError("Connecting to Delta needs the API key and secret. Add them with Edit details.")
        async with self._client() as client:
            await api.call(client, "GET", BALANCES, credentials, during_login=True)
            user_id = await self._user_id(client, credentials)
        return Session(
            access_token=credentials["api_key"].strip(),
            expires_at=datetime.now(UTC) + KEY_SESSION,
            client_id=user_id,
        )

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        async with self._client() as client:
            await api.call(client, "GET", BALANCES, credentials)
            user_id = await self._user_id(client, credentials)
        return {"client_id": user_id, "user_name": None}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        async with self._client() as client:
            result: Any = await api.call(client, "GET", BALANCES, credentials)
        wallets = [row for row in result if isinstance(row, dict)] if isinstance(result, list) else []
        rows = []
        for wallet in wallets:
            symbol = text(wallet.get("asset_symbol")) or "?"
            rows.append(
                FundsRow(
                    symbol,
                    available_margin=amount(wallet.get("available_balance")),
                    used_margin=amount(wallet.get("blocked_margin")),
                    cash=amount(wallet.get("balance")),
                    currency=symbol,
                )
            )
        held = [row for row in rows if not is_empty(row)]
        rupees = total(*(wallet.get("balance_inr") for wallet in wallets))
        if rupees is not None:
            held.append(
                FundsRow(
                    "All wallets in rupees",
                    available_margin=total(*(wallet.get("available_balance_inr") for wallet in wallets)),
                    cash=rupees,
                )
            )
        return Funds(tuple(held or rows[:1]), note="Each wallet row is in that wallet's own asset.")

    async def leverage_limits(self, symbol: str) -> leverage_api.Limits:
        async with self._client() as client:
            return await leverage_api.limits(client, symbol)

    async def leverage(self, credentials: dict[str, str], product_id: int) -> leverage_api.Leverage:
        async with self._client() as client:
            return await leverage_api.read(client, credentials, product_id)

    async def set_leverage(
        self, credentials: dict[str, str], product_id: int, value: Decimal
    ) -> leverage_api.Leverage:
        async with self._client() as client:
            return await leverage_api.change(client, credentials, product_id, value)

    async def _user_id(self, client: httpx.AsyncClient, credentials: dict[str, str]) -> str | None:
        try:
            data: Any = await api.call(client, "GET", PREFERENCES, credentials)
        except SessionExpired:
            raise
        except BrokerError:
            return None
        return text(data.get("user_id")) if isinstance(data, dict) else None
