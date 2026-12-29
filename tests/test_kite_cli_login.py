import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl

import httpx
import pytest

from backend.exceptions.errors import FieldErrors
from backend.services.accounts.accounts_credentials import _merge_credentials
from brokers.kite import Kite
from brokers.kite.orders import KiteOrders
from brokers.shared.base import BrokerError, Session

CLI = Kite.spec.login_method("kite_cli")
CONNECT = Kite.spec.login_method("connect")
SAVED = {"api_key": "kitecli", "user_id": "AB1234", "app_uuid": "11111111-1111-4111-8111-111111111111"}
TOTP = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def kite(replies, seen):
    def answer(request):
        seen.append(request)
        status, body = replies[request.url.path]
        return httpx.Response(status, json=body)

    return httpx.MockTransport(answer)


def success(data):
    return 200, {"status": "success", "data": data}


def challenge(*types):
    return success({"user_id": "AB1234", "request_id": "req-1", "twofa_type": types[0], "twofa_types": types})


LOGIN = "/trusted/kitecli/user/AB1234/login"
TWOFA = "/trusted/kitecli/user/AB1234/twofa"
TOKEN = success({"access_token": "token-1", "user_name": "Test User"})


def form(request):
    return dict(parse_qsl(request.content.decode()))


def test_code_login():
    seen = []
    broker = Kite(kite({LOGIN: challenge("app_code", "sms"), TWOFA: TOKEN, f"{TWOFA}/generate_otp": success(True)}, seen))

    async def run():
        asked = await broker.start_code_login({**SAVED, "password": "secret&+"})
        await broker.send_login_code(SAVED, asked.request_id)
        return asked, await broker.finish_code_login(SAVED, asked.request_id, "sms", "123456")

    asked, session = asyncio.run(run())
    assert asked.method == "app_code"
    assert [(method.id, method.sent) for method in asked.methods] == [("app_code", False), ("sms", True)]
    assert (session.access_token, session.client_id, session.user_name) == ("token-1", "AB1234", "Test User")
    assert datetime.now(UTC) < session.expires_at <= datetime.now(UTC) + timedelta(days=1)
    assert {request.url.host for request in seen} == {"api-mobile.kite.trade"}
    assert {request.headers["X-Kite-App-UUID"] for request in seen} == {SAVED["app_uuid"]}
    assert [form(request) for request in seen] == [
        {"password": "secret&+"},
        {"request_id": "req-1", "twofa_type": "sms"},
        {"request_id": "req-1", "twofa_type": "sms", "twofa_value": "123456"},
    ]


def test_automatic_login_uses_totp():
    seen = []
    broker = Kite(kite({LOGIN: challenge("app_code", "totp"), TWOFA: TOKEN}, seen))
    session = asyncio.run(broker.auto_login({**SAVED, "password": "secret", "totp_secret": TOTP}))
    assert session.access_token == "token-1"
    assert form(seen[-1])["twofa_type"] == "totp"
    assert len(form(seen[-1])["twofa_value"]) == 6


def test_automatic_login_without_totp_sends_no_code():
    seen = []
    broker = Kite(kite({LOGIN: challenge("app_code")}, seen))
    with pytest.raises(BrokerError, match="didn't offer TOTP"):
        asyncio.run(broker.auto_login({**SAVED, "password": "secret", "totp_secret": TOTP}))
    assert len(seen) == 1


@pytest.mark.parametrize("status", [200, 403])
def test_refused_login(status):
    refusal = {"status": "error", "message": "Invalid username or password.", "error_type": "UserException"}
    broker = Kite(kite({LOGIN: (status, refusal)}, []))
    with pytest.raises(BrokerError, match="Invalid username or password."):
        asyncio.run(broker.start_code_login({**SAVED, "password": "secret"}))


@pytest.mark.parametrize(
    "credentials,host",
    [(SAVED, "api-mobile.kite.trade"), ({"api_key": "own-key", "api_secret": "s"}, "api.kite.trade")],
)
def test_requests_follow_the_login_method(credentials, host):
    seen = []
    replies = {"/user/profile": success({"user_id": "AB1234"}), "/orders": success([])}
    session = Session("token-1", datetime.now(UTC) + timedelta(hours=1))

    async def run():
        await Kite(kite(replies, seen)).verify(credentials, session)
        orders = KiteOrders(kite(replies, seen))
        await orders.order_book(credentials, session)
        await orders.aclose()

    asyncio.run(run())
    assert {request.url.host for request in seen} == {host}
    assert {request.headers["Authorization"] for request in seen} == {f"token {credentials['api_key']}:token-1"}
    assert all(("X-Kite-App-UUID" in request.headers) == (credentials is SAVED) for request in seen)


def test_saved_details_per_login_method():
    saved, _ = _merge_credentials(Kite.spec, {}, {"user_id": "ab1234"}, False, CLI)
    assert saved == {"api_key": "kitecli", "user_id": "AB1234", "app_uuid": saved["app_uuid"]}
    again, changed = _merge_credentials(Kite.spec, saved, {}, False, CLI)
    assert again == saved and not changed

    own = {"api_key": "own-key", "api_secret": "own-secret"}
    connect, changed = _merge_credentials(Kite.spec, saved, own, False, CONNECT)
    assert connect == own and changed

    with pytest.raises(FieldErrors) as missing:
        _merge_credentials(Kite.spec, {}, {}, True, CLI)
    assert set(missing.value.fields) == {
        "credentials.user_id",
        "credentials.password",
        "credentials.totp_secret",
    }
    with pytest.raises(FieldErrors) as missing:
        _merge_credentials(Kite.spec, saved, {}, False, CONNECT)
    assert "credentials.api_secret" in missing.value.fields
