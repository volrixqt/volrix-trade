from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.requests import HTTPConnection

from ...config.settings import settings
from ..domain.address import public_url

DEFAULT_PORTS = {"http": 80, "https": 443}


def _address(text: str) -> str | None:
    value = text.strip()
    if value.startswith("["):
        value = value[1:].split("]", 1)[0]
    elif value.count(":") == 1:
        value = value.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def forwarded_chain(headers: Headers | Mapping[str, str]) -> list[str]:
    name = "x-forwarded-for"
    lines = headers.getlist(name) if isinstance(headers, Headers) else [headers.get(name, "")]
    return [part.strip() for part in ",".join(lines).split(",") if part.strip()]


def client_address(request: HTTPConnection) -> str:
    peer = request.client.host if request.client else "unknown"
    hops = settings.trusted_proxy_hops
    if hops <= 0:
        return peer
    chain = forwarded_chain(request.headers)
    if len(chain) < hops:
        return peer
    return _address(chain[-hops]) or peer


def came_through_proxy(request: HTTPConnection) -> bool:
    return settings.trusted_proxy_hops <= 0 or bool(forwarded_chain(request.headers))


def is_https(headers: Headers) -> bool:
    if settings.cookie_secure:
        return True
    if settings.trusted_proxy_hops <= 0:
        return False
    return headers.get("x-forwarded-proto", "").split(",")[-1].strip().lower() == "https"


def origin_of(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or not parts.hostname:
        return None
    return scheme, parts.hostname.lower().rstrip("."), port or DEFAULT_PORTS[scheme]


def addressed_host(headers: Headers) -> str:
    if settings.trusted_proxy_hops > 0:
        forwarded = headers.get("x-forwarded-host", "").split(",")[-1].strip()
        if forwarded:
            return forwarded
    return headers.get("host", "").strip()


def request_origin(headers: Headers) -> str:
    scheme = "https" if is_https(headers) else "http"
    found = origin_of(f"{scheme}://{addressed_host(headers)}")
    if found is None:
        return public_url().rstrip("/")
    scheme, host, port = found
    host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host}" if port == DEFAULT_PORTS[scheme] else f"{scheme}://{host}:{port}"


def _host_port(host: str, scheme: str) -> tuple[str, int] | None:
    found = origin_of(f"{scheme}://{host}")
    return (found[1], found[2]) if found else None


def own_origins() -> set[tuple[str, str, int]]:
    urls = (public_url(), settings.public_url, *settings.allowed_origins)
    return {found for found in (origin_of(url) for url in urls) if found is not None}


def same_origin(headers: Headers) -> bool:
    origin = headers.get("origin")
    if origin is None:
        return headers.get("sec-fetch-site", "same-origin").strip().lower() in ("same-origin", "none")
    found = origin_of(origin)
    if found is None:
        return False
    if found in own_origins():
        return True
    scheme, host, port = found
    if settings.trusted_proxy_hops > 0:
        proto = headers.get("x-forwarded-proto", "").split(",")[-1].strip().lower()
        if proto in DEFAULT_PORTS and proto != scheme:
            return False
    return _host_port(addressed_host(headers), scheme) == (host, port)


def has_body(headers: Headers) -> bool:
    if "transfer-encoding" in headers:
        return True
    length = headers.get("content-length", "").strip()
    return bool(length) and length != "0"


def is_json(headers: Headers) -> bool:
    kind = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return kind == "application/json" or (kind.startswith("application/") and kind.endswith("+json"))
