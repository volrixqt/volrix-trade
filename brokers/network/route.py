from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from socksio import SOCKSError

from ..shared.base import RouteFailed, safe_message

PROXY_TYPES = ("http", "https", "socks5")
TOKEN_TYPES = ("http", "https")
AUTH_REFUSED = "the proxy refused the user ID or password"
TOKEN_REFUSED = "the proxy refused the access token"
LOGIN_NEEDED = "the proxy asks for a login; add its user ID and password or its access token"
AUTH_WORDS = ("407", "username/password", "username_password", "authentication")
RULE_WORDS = ("not_allowed", "ruleset")
RETRY_CODES = (408, 429)
NOT_ACCEPTED = "the proxy didn't accept the connection"
NO_ANSWER = "the proxy didn't answer in time"
UNREADABLE = (
    "the proxy closed the connection or sent an answer that couldn't be read; "
    "check the static IP's type and port"
)
PROXY, PROXY_TLS, HANDSHAKE, BROKER, SENT = "proxy", "proxy_tls", "handshake", "broker", "sent"
STEPS = {
    "connection.connect_tcp": PROXY,
    "socks.connect_tcp": PROXY,
    "connection.start_tls": PROXY_TLS,
    "socks.setup_socks5_connection": HANDSHAKE,
    "proxy.start_tls": BROKER,
    "socks.start_tls": BROKER,
}
SEND_STEPS = ("http11.send_request_headers", "http2.send_request_headers")


@dataclass(frozen=True)
class Route:
    id: int
    label: str
    url: str = field(repr=False)
    token: str | None = field(default=None, repr=False)

    @property
    def proxy(self) -> httpx.Proxy:
        headers = {"Proxy-Authorization": f"Bearer {self.token}"} if self.token else None
        return httpx.Proxy(self.url, headers=headers)

    @property
    def refused(self) -> str:
        if self.token:
            return TOKEN_REFUSED
        return AUTH_REFUSED if urlsplit(self.url).username else LOGIN_NEEDED

    @property
    def masked(self) -> str:
        return mask_url(self.url)

    def failure(self, reason: str) -> str:
        return f"Couldn't connect through static IP '{self.label}': {reason}."

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "url": self.url, "token": self.token}

    @classmethod
    def from_dict(cls, data: Any) -> Route | None:
        if not isinstance(data, dict) or not data.get("url"):
            return None
        token = data.get("token")
        return cls(
            int(data["id"]), str(data.get("label") or ""), str(data["url"]), str(token) if token else None
        )


def proxy_url(
    kind: str, host: str, port: int, username: str | None = None, password: str | None = None
) -> str:
    if kind not in PROXY_TYPES:
        raise ValueError(f"Unknown proxy type {kind!r}")
    auth = ""
    if username:
        auth = quote(username, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        auth += "@"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{kind}://{auth}{host}:{int(port)}"


def mask_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    user = ""
    if parts.username:
        user = parts.username + (":****" if parts.password else "") + "@"
    return f"{parts.scheme}://{user}{host}{port}"


def proxy_reason(message: str, refused: str = AUTH_REFUSED) -> tuple[str, bool]:
    text = " ".join(message.split())
    lowered = text.lower()
    status = re.match(r"(\d{3})\b", text)
    code = int(status.group(1)) if status else None
    if code == 401 or any(word in lowered for word in AUTH_WORDS):
        return refused, False
    shown = safe_message(text, 80)
    if (code and code < 500 and code not in RETRY_CODES) or any(word in lowered for word in RULE_WORDS):
        return (
            f"the proxy refused to connect to the broker ({shown}); check that it allows this server",
            False,
        )
    if status or "could not connect" in lowered:
        return f"the proxy couldn't open a connection to the broker ({shown})", True
    return f"the proxy failed ({shown or 'no reason given'})", True


def _detail(exc: BaseException) -> str:
    return safe_message(str(exc), 80) or type(exc).__name__


class Progress:
    def __init__(self, chained: Any = None):
        self.step: str | None = None
        self.chained = chained

    async def __call__(self, name: str, info: dict[str, Any]) -> None:
        step, _, event = name.rpartition(".")
        if event == "started" and self.step != SENT:
            if step in SEND_STEPS:
                method = getattr(info.get("request"), "method", b"")
                self.step = HANDSHAKE if method == b"CONNECT" else SENT
            elif step in STEPS:
                self.step = STEPS[step]
        if self.chained is not None:
            await self.chained(name, info)


def unsent_reason(step: str | None, exc: httpx.TransportError) -> tuple[str, bool] | None:
    timeout = isinstance(exc, httpx.TimeoutException)
    if step == SENT:
        return None
    if step == BROKER:
        if timeout:
            return "the broker didn't answer through the proxy in time", True
        return f"the connection through the proxy to the broker failed ({_detail(exc)})", True
    if step in (PROXY, PROXY_TLS, HANDSHAKE) and timeout:
        return NO_ANSWER, True
    if step == PROXY_TLS:
        return "the secure connection to the proxy failed; check that it is an HTTPS proxy and the port", True
    if step == PROXY and isinstance(exc, httpx.ConnectError):
        return NOT_ACCEPTED, True
    if step in (PROXY, HANDSHAKE):
        return UNREADABLE, True
    if isinstance(exc, httpx.ConnectTimeout):
        return NO_ANSWER, True
    if isinstance(exc, httpx.ConnectError):
        return NOT_ACCEPTED, True
    return None


class RouteTransport(httpx.AsyncBaseTransport):
    def __init__(self, route: Route, inner: httpx.AsyncBaseTransport | None = None, **options: Any):
        self.route = route
        self.inner = inner or httpx.AsyncHTTPTransport(proxy=route.proxy, **{"trust_env": False, **options})

    def _failed(self, reason: str, transient: bool, request: httpx.Request) -> RouteFailed:
        return RouteFailed(
            self.route.failure(reason), route_id=self.route.id, transient=transient, request=request
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        progress = Progress(request.extensions.get("trace"))
        request.extensions = {**request.extensions, "trace": progress}
        try:
            response = await self.inner.handle_async_request(request)
        except RouteFailed:
            raise
        except httpx.ProxyError as exc:
            reason, transient = proxy_reason(str(exc), self.route.refused)
            raise self._failed(reason, transient, request) from None
        except SOCKSError:
            raise self._failed(UNREADABLE, True, request) from None
        except httpx.TransportError as exc:
            unsent = unsent_reason(progress.step, exc)
            if unsent is None:
                raise
            raise self._failed(*unsent, request) from None
        if response.status_code == 407:
            await response.aclose()
            raise self._failed(self.route.refused, False, request)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


def routed(
    transport: httpx.AsyncBaseTransport | None, route: Route | None, **options: Any
) -> httpx.AsyncBaseTransport | None:
    if route is None:
        return transport
    return RouteTransport(route, transport, **options)
