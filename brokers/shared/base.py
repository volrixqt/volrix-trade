from __future__ import annotations

import binascii
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
import pyotp

IST = ZoneInfo("Asia/Kolkata")

OrderState = Literal["pending", "filled", "cancelled", "rejected", "unknown"]


@dataclass(frozen=True)
class BrokerReply:
    broker: str
    http_status: int | None = None
    code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.broker,
            "http_status": self.http_status,
            "code": self.code,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: Any) -> BrokerReply | None:
        if not isinstance(data, dict) or not data.get("id"):
            return None
        status = data.get("http_status")
        return cls(
            str(data["id"]),
            int(status) if isinstance(status, int) else None,
            reply_code(data.get("code")),
            safe_message(data.get("message"), REPLY_LIMIT),
        )


REPLY_LIMIT = 500


def reply_code(value: object) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    return safe_message(str(value), 80)


def broker_reply(
    broker: str, response: httpx.Response | None = None, code: object = None, message: object = None
) -> BrokerReply:
    said = safe_message(message, REPLY_LIMIT)
    if said is None and code is None and response is not None:
        said = plain_text(response)
    return BrokerReply(
        broker,
        response.status_code if response is not None else None,
        reply_code(code),
        said,
    )


class Answer:
    def __init__(
        self,
        broker: str,
        response: httpx.Response,
        body: Any,
        read: Callable[[Any], tuple[object, object]] | None = None,
    ):
        self.broker = broker
        self.response = response
        self.body = body
        self._read = read
        self._reply: BrokerReply | None = None

    @property
    def reply(self) -> BrokerReply:
        if self._reply is None:
            code, message = self._read(self.body) if self._read is not None else (None, None)
            self._reply = broker_reply(self.broker, self.response, code, message)
        return self._reply


def json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError):
        return None


def plain_text(response: httpx.Response) -> str | None:
    if "html" in response.headers.get("content-type", "").lower():
        return None
    try:
        text = response.text.strip()
    except (httpx.ResponseNotRead, UnicodeDecodeError):
        return None
    if text[:1] in ("<", "{", "["):
        return None
    return safe_message(text, REPLY_LIMIT)


def failure(kind: str, reply: BrokerReply | None = None) -> dict[str, Any]:
    return {"kind": kind, "broker": reply.to_dict() if reply else None}


class BrokerError(Exception):
    kind = "rejected"

    def __init__(
        self, message: str, *, status: int = 400, body: dict | None = None, reply: BrokerReply | None = None
    ):
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body
        self.reply = reply

    def to_error(self) -> dict[str, Any]:
        return failure(self.kind, self.reply)


class BrokerUnreachable(BrokerError):
    kind = "unreachable"

    def __init__(self, message: str, *, body: dict | None = None, reply: BrokerReply | None = None):
        super().__init__(message, status=503, body=body, reply=reply)


class UnreadableAnswer(BrokerUnreachable):
    kind = "invalid_response"


class BrokerNotReached(BrokerError):
    kind = "unreachable"

    def __init__(self, message: str):
        super().__init__(message, status=503)


class RateLimited(BrokerError):
    kind = "rate_limited"

    def __init__(self, message: str, *, reply: BrokerReply | None = None):
        super().__init__(message, status=503, reply=reply)


class SessionExpired(BrokerError):
    kind = "session_expired"

    def __init__(self, message: str, *, reply: BrokerReply | None = None):
        super().__init__(message, status=409, reply=reply)


class PermissionDenied(BrokerError):
    kind = "permission"


class RouteError(BrokerError):
    kind = "static_ip"

    def __init__(self, message: str, *, route_id: int | None = None, transient: bool = False):
        super().__init__(message, status=503 if transient else 502)
        self.route_id = route_id
        self.transient = transient


class RouteFailed(httpx.TransportError):
    def __init__(self, message: str, *, route_id: int | None, transient: bool, request=None):
        super().__init__(message, request=request)
        self.message = message
        self.route_id = route_id
        self.transient = transient


@dataclass(frozen=True)
class CredentialField:
    key: str
    label: str
    group: Literal["app", "auto_login"]
    secret: bool = True
    help: str = ""
    placeholder: str = ""


@dataclass(frozen=True)
class LoginMethod:
    """One way to log in to a broker that offers several. The first one a broker lists is its default."""

    id: str
    name: str
    summary: str
    console_help: str
    auto_login_help: str
    fields: tuple[str, ...]
    fixed: dict[str, str] = field(default_factory=dict)
    device_field: str = ""
    redirect_login: bool = True
    code_login: bool = False


@dataclass(frozen=True)
class CodeMethod:
    id: str
    label: str
    hint: str = ""
    sent: bool = False


@dataclass(frozen=True)
class CodeChallenge:
    request_id: str
    method: str
    methods: tuple[CodeMethod, ...]


@dataclass(frozen=True)
class BrokerSpec:
    id: str
    name: str
    fields: tuple[CredentialField, ...]
    console_url: str
    console_help: str
    redirect_help: str
    auto_login_help: str
    default_test_symbol: str
    exchange: str = "NSE"
    echoes_state: bool = True
    redirect_login: bool = True
    test_orders: bool = True
    simulated: bool = False
    login_methods: tuple[LoginMethod, ...] = ()

    def login_method(self, method_id: str | None = None) -> LoginMethod | None:
        found = next((method for method in self.login_methods if method.id == method_id), None)
        return found or (self.login_methods[0] if self.login_methods else None)


@dataclass(frozen=True)
class Session:
    access_token: str
    expires_at: datetime
    client_id: str | None = None
    user_name: str | None = None
    extra: dict[str, str] = field(default_factory=dict)
    notice: str | None = None
    refresh_token: str | None = None
    refresh_expires_at: datetime | None = None


@dataclass(frozen=True)
class TestOrderRequest:
    __test__ = False

    symbol: str
    price: Decimal
    after_market: bool
    tag: str
    exchange: str = "NSE"
    quantity: int = 1


@dataclass(frozen=True)
class OrderResult:
    order_id: str
    state: OrderState
    broker_status: str | None = None
    exchange_order_id: str | None = None
    message: str | None = None


def totp_now(secret: str) -> str:
    try:
        return pyotp.TOTP(normalize_totp_secret(secret)).now()
    except (binascii.Error, ValueError, TypeError):
        raise BrokerError("The saved TOTP key isn't valid. Edit the account and enter it again.") from None


def normalize_totp_secret(secret: str) -> str:
    return "".join(secret.split()).upper()


def is_valid_totp_secret(secret: str) -> bool:
    try:
        pyotp.TOTP(normalize_totp_secret(secret)).now()
    except (binascii.Error, ValueError, TypeError):
        return False
    return len(normalize_totp_secret(secret)) >= 16


def next_ist(at: time, *, now: datetime, days: int = 0) -> datetime:
    local = now.astimezone(IST)
    candidate = datetime.combine(local.date() + timedelta(days=days), at, IST)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate


def safe_message(value: object, limit: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] or None


def transport_failure(name: str, exc: httpx.HTTPError) -> BrokerError:
    if isinstance(exc, RouteFailed):
        return RouteError(exc.message, route_id=exc.route_id, transient=exc.transient)
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return BrokerNotReached(f"Couldn't reach {name}. Check this server's internet connection.")
    if isinstance(exc, httpx.TimeoutException):
        return BrokerUnreachable(f"{name} didn't respond in time. Try again.")
    return BrokerUnreachable(f"Couldn't reach {name}. Check this server's internet connection.")
