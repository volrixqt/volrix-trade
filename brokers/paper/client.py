from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from ..network.route import Route
from ..shared.base import BrokerSpec, Session
from ..shared.funds import Funds

SESSION_DAYS = 36500
USER_NAME = "Paper broker"


def new_session() -> Session:
    return Session(
        access_token="paper_" + secrets.token_urlsafe(24),
        expires_at=datetime.now(UTC) + timedelta(days=SESSION_DAYS),
        user_name=USER_NAME,
    )


class Paper:
    spec = BrokerSpec(
        id="paper",
        name="Paper broker",
        fields=(),
        console_url="",
        console_help=(
            "A simulated broker for forward testing. Orders never reach an exchange: Volrix fills them from "
            "its own streamed market data and keeps them in its database. No broker app or credentials needed."
        ),
        redirect_help="",
        auto_login_help="The Paper broker is always logged in and needs no login details.",
        default_test_symbol="IDEA",
        redirect_login=False,
        test_orders=False,
        simulated=True,
    )

    def __init__(self, transport: object | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    async def auto_login(self, credentials: dict[str, str], redirect_url: str = "") -> Session:
        return new_session()

    async def verify(self, credentials: dict[str, str], session: Session) -> dict[str, str | None]:
        return {"client_id": None, "user_name": USER_NAME}

    async def funds(self, credentials: dict[str, str], session: Session) -> Funds:
        return Funds(
            (), note="The paper broker fills orders without a balance, so it has no funds or margin."
        )
