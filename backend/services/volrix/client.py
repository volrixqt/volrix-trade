from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

SCOPE = "strategies:read"
TIMEOUT = httpx.Timeout(15.0, connect=5.0)
ENDPOINT_SUFFIX = "_endpoint"
DEFAULT_PORTS = {"http": 80, "https": 443}
STRATEGY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
NO_SUCH_STRATEGY = "That strategy isn't in this Volrix account."

log = logging.getLogger("volrix.volrix")


class VolrixError(Exception):
    def __init__(self, message: str, status: int = 0, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code

    @property
    def reconnect(self) -> bool:
        return self.code == "invalid_grant" or self.status == 403

    @property
    def unregistered(self) -> bool:
        return self.code == "invalid_client" or (self.status == 401 and self.code is None)


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def origin_of(url: object) -> tuple[str, str, int] | None:
    if not isinstance(url, str) or any(ord(char) <= 32 or char == "\\" for char in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or not parts.hostname or parts.username or parts.password:
        return None
    return scheme, parts.hostname.lower().rstrip("."), port or DEFAULT_PORTS[scheme]


@dataclass(frozen=True)
class Endpoints:
    base: str
    web: str = ""

    def trusted(self) -> set[tuple[str, str, int]]:
        return {found for found in (origin_of(self.base), origin_of(self.web)) if found is not None}

    def allowed(self, url: object) -> bool:
        found = origin_of(url)
        return found is not None and found in self.trusted()

    def get(self, registration: dict[str, Any], name: str, path: str) -> str:
        given = registration.get(f"{name}{ENDPOINT_SUFFIX}")
        if given and self.allowed(given):
            return given
        if given:
            log.warning("Ignored a Volrix %s address that isn't on %s", name, self.base)
        return f"{self.base}{path}"

    def pinned(self, registration: dict[str, Any]) -> dict[str, Any]:
        return {
            key: value
            for key, value in registration.items()
            if not key.endswith(ENDPOINT_SUFFIX) or self.allowed(value)
        }


def _message(response: httpx.Response) -> tuple[str, str | None]:
    try:
        body = response.json()
    except ValueError:
        return f"Volrix answered {response.status_code}.", None
    if isinstance(body, dict):
        code = body.get("error") if isinstance(body.get("error"), str) else None
        text = body.get("error_description") or body.get("message") or body.get("detail") or code
        if isinstance(text, str) and text:
            return text, code
    return f"Volrix answered {response.status_code}.", None


class VolrixClient:
    def __init__(
        self,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        web_url: str = "",
        route_url: str | None = None,
    ):
        self.base = base_url.rstrip("/")
        self.route = route_url.rstrip("/") if route_url else None
        self.endpoints = Endpoints(self.base, web_url.rstrip("/"))
        self.transport = transport
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _http(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._loop is not loop:
            self._client = httpx.AsyncClient(
                timeout=TIMEOUT,
                transport=self.transport,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
            self._loop = loop
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        self._loop = None
        if client is not None and not client.is_closed:
            await client.aclose()

    def routed(self, url: str) -> str:
        if self.route is None or not (url == self.base or url.startswith(f"{self.base}/")):
            return url
        return f"{self.route}{url[len(self.base):]}"

    def host_header(self, url: str) -> dict[str, str]:
        if self.routed(url) == url:
            return {}
        return {"Host": urlsplit(self.base).netloc}

    async def _call(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = {**self.host_header(url), **(kwargs.pop("headers", None) or {})}
        try:
            response = await self._http().request(method, self.routed(url), headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise VolrixError(f"Couldn't reach Volrix: {type(exc).__name__}.") from None
        if response.status_code >= 400:
            message, code = _message(response)
            raise VolrixError(message, response.status_code, code)
        return response

    async def register(self, name: str, redirect_uris: list[str], version: str) -> dict[str, Any]:
        response = await self._call(
            "POST",
            f"{self.base}/oauth/live/instances",
            json={"instance_name": name, "redirect_uris": redirect_uris, "software_version": version},
        )
        return self._reply(response)

    def _reply(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise VolrixError("Volrix sent an answer this instance can't read.", 502)
        return self.endpoints.pinned(body)

    async def update_instance(self, registration: dict[str, Any], **fields: Any) -> dict[str, Any]:
        response = await self._call(
            "PATCH",
            self.endpoints.get(registration, "instance", "/oauth/live/instance"),
            json=fields,
            headers={"Authorization": f"Bearer {registration['registration_access_token']}"},
        )
        return self._reply(response)

    def authorize_url(
        self, registration: dict[str, Any], redirect_uri: str, challenge: str, state: str
    ) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": registration["client_id"],
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "scope": SCOPE,
            }
        )
        return f"{self.endpoints.get(registration, 'authorization', '/oauth/authorize')}?{query}"

    async def _token(self, registration: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
        response = await self._call(
            "POST",
            self.endpoints.get(registration, "token", "/oauth/token"),
            data={**form, "client_id": registration["client_id"]},
        )
        return response.json()

    async def exchange(
        self, registration: dict[str, Any], code: str, redirect_uri: str, verifier: str
    ) -> dict[str, Any]:
        return await self._token(
            registration,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )

    async def refresh(self, registration: dict[str, Any], refresh_token: str) -> dict[str, Any]:
        return await self._token(
            registration, {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def revoke(self, registration: dict[str, Any], token: str) -> None:
        await self._call(
            "POST",
            self.endpoints.get(registration, "revocation", "/oauth/revoke"),
            data={"token": token, "client_id": registration["client_id"], "token_type_hint": "refresh_token"},
        )

    async def _data(self, url: str, access: str, params: dict[str, Any] | None = None) -> Any:
        response = await self._call("GET", url, params=params, headers={"Authorization": f"Bearer {access}"})
        body = response.json()
        return body.get("data") if isinstance(body, dict) and "data" in body else body

    async def strategies(
        self, registration: dict[str, Any], access: str, search: str, limit: int, offset: int
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if search:
            params["search"] = search
        url = self.endpoints.get(registration, "strategies", "/live/v1/strategies")
        return await self._data(url, access, params)

    async def strategy(self, registration: dict[str, Any], access: str, strategy_id: str) -> dict[str, Any]:
        if not STRATEGY_ID.fullmatch(strategy_id):
            raise VolrixError(NO_SUCH_STRATEGY, 404)
        url = self.endpoints.get(registration, "strategies", "/live/v1/strategies")
        return await self._data(f"{url.rstrip('/')}/{quote(strategy_id, safe='')}", access)

    async def shared(self, token: str) -> dict[str, Any]:
        response = await self._call("GET", f"{self.base}/strategies/shared/{quote(token, safe='')}")
        body = response.json()
        data = body.get("data") if isinstance(body, dict) and "data" in body else body
        if not isinstance(data, dict):
            raise VolrixError("Volrix sent something that isn't a strategy.", 502)
        return data
