"""Signs in to Kite the way Zerodha's kite-cli does: user ID, password, then a verification code."""

from __future__ import annotations

import os
from datetime import UTC, datetime, time
from typing import Any
from urllib.parse import quote

import httpx

from ..shared.base import BrokerError, CodeChallenge, CodeMethod, LoginMethod, Session, next_ist, safe_message

METHOD_ID = "kite_cli"
API_KEY = "kitecli"
API = (os.environ.get("KITE_CLI_API_URL") or "https://api-mobile.kite.trade").rstrip("/")

METHOD = LoginMethod(
    id=METHOD_ID,
    name="kite-cli",
    summary="Your Kite user ID, password and code. No API app needed.",
    console_help=(
        "Volrix signs in through the same API as Zerodha's kite-cli, so you don't need a Kite Connect app. "
        "You enter your password and a verification code each day, or turn on automatic login."
    ),
    auto_login_help=(
        "Volrix signs in every trading day with your user ID, password and TOTP key. This needs external "
        "TOTP turned on in Kite. Without it, leave this off and log in with a code each day."
    ),
    fields=("user_id",),
    fixed={"api_key": API_KEY},
    device_field="app_uuid",
    redirect_login=False,
    code_login=True,
)

LABELS = {
    "app_code": ("Mobile app code", "Open the Kite mobile app to get this code."),
    "sms": ("SMS or email OTP", "Kite sends the code to your registered mobile number and email."),
    "totp": ("External TOTP", "The 6-digit code from your authenticator app."),
    "pin": ("PIN", ""),
}


def uses_cli(credentials: dict[str, str]) -> bool:
    return credentials.get("api_key") == API_KEY


def headers(credentials: dict[str, str]) -> dict[str, str]:
    app_uuid = credentials.get(METHOD.device_field)
    return {"X-Kite-App-UUID": app_uuid} if app_uuid else {}


def _path(credentials: dict[str, str], *steps: str) -> str:
    user_id = credentials.get("user_id")
    if not user_id:
        raise BrokerError("Add your Kite user ID with Edit details, then log in again.")
    return "/" + "/".join(quote(part, safe="") for part in ("trusted", API_KEY, "user", user_id, *steps))


async def _post(client: httpx.AsyncClient, credentials: dict[str, str], steps: tuple[str, ...], data) -> Any:
    from .client import _answer

    return await _answer(
        client,
        "POST",
        _path(credentials, *steps),
        api=API,
        headers=headers(credentials),
        data=data,
        during_login=True,
    )


async def start(client: httpx.AsyncClient, credentials: dict[str, str]) -> CodeChallenge:
    if not credentials.get("password"):
        raise BrokerError("Enter your Kite password.")
    data, answer = await _post(client, credentials, ("login",), {"password": credentials["password"]})
    data = data if isinstance(data, dict) else {}
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise BrokerError("Kite didn't ask for a verification code. Try again.", reply=answer.reply)
    default = str(data.get("twofa_type") or "")
    offered = data.get("twofa_types")
    ids = [str(item) for item in offered] if isinstance(offered, list) else []
    if default and default not in ids:
        ids.insert(0, default)
    if not ids:
        raise BrokerError("Kite didn't say how to verify this login. Try again.", reply=answer.reply)
    return CodeChallenge(
        request_id=request_id,
        method=default or ids[0],
        methods=tuple(CodeMethod(item, *LABELS.get(item, (item, "")), sent=item == "sms") for item in ids),
    )


async def send_code(client: httpx.AsyncClient, credentials: dict[str, str], request_id: str) -> None:
    await _post(
        client, credentials, ("twofa", "generate_otp"), {"request_id": request_id, "twofa_type": "sms"}
    )


async def finish(
    client: httpx.AsyncClient, credentials: dict[str, str], request_id: str, method: str, code: str
) -> Session:
    data, answer = await _post(
        client,
        credentials,
        ("twofa",),
        {"request_id": request_id, "twofa_type": method, "twofa_value": code},
    )
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise BrokerError("Kite didn't return an access token. Try logging in again.", reply=answer.reply)
    return Session(
        access_token=token,
        expires_at=next_ist(time(6, 0), now=datetime.now(UTC)),
        client_id=credentials["user_id"],
        user_name=safe_message(data.get("user_name")),
    )
