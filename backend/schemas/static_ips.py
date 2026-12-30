from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from brokers.network.route import PROXY_TYPES

from .addresses import inside_server, local_name

HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
INSIDE_SERVER = (
    "Use the proxy's public or LAN address, like proxy.example.com or 203.0.113.10. Names without a dot "
    "and addresses inside this server (localhost, 127.x, 169.254.x) aren't accepted."
)
TOKEN_PREFIX = re.compile(r"(?:proxy-authorization:\s*)?(?:bearer(?:\s+|$))?", re.IGNORECASE)
HOSTNAME = re.compile(rf"(?=.{{1,253}}$){HOST_LABEL}(?:\.{HOST_LABEL})*\.?")


def _clean_label(value: str) -> str:
    label = " ".join(value.split())
    if not label:
        raise ValueError("Enter a name for this static IP.")
    if len(label) > 80:
        raise ValueError("Use at most 80 characters.")
    return label


def _clean_type(value: str) -> str:
    kind = value.strip().lower()
    if kind not in PROXY_TYPES:
        raise ValueError("Choose HTTP, HTTPS or SOCKS5.")
    return kind


def _clean_host(value: str) -> str:
    host = value.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host:
        raise ValueError("Enter the proxy's host name or IP address.")
    try:
        address = str(ipaddress.ip_address(host))
    except ValueError:
        address = None
    if address is not None:
        if inside_server(address):
            raise ValueError(INSIDE_SERVER)
        return address
    if not HOSTNAME.fullmatch(host):
        raise ValueError(
            "Enter only the host, like proxy.example.com or 203.0.113.10, without http:// or a port."
        )
    host = host.lower().rstrip(".")
    if local_name(host):
        raise ValueError(INSIDE_SERVER)
    return host


def _clean_port(value: Any) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("Enter a port from 1 to 65535.") from None
    if not 1 <= port <= 65535:
        raise ValueError("Enter a port from 1 to 65535.")
    return port


def _clean_secret(value: str | None, what: str) -> str | None:
    if value is None:
        return None
    if len(value) > 255:
        raise ValueError(f"Use at most 255 characters for the {what}.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"The {what} can't contain line breaks or control characters.")
    return value


def _clean_username(value: str | None) -> str | None:
    username = _clean_secret(value.strip(), "user ID") if value else None
    if username and ":" in username:
        raise ValueError("The user ID can't contain a colon (:); proxies can't accept one.")
    return username


def _clean_token(value: str | None) -> str | None:
    if value is None:
        return None
    token = TOKEN_PREFIX.sub("", value.strip())
    if len(token) > 4096:
        raise ValueError("Use at most 4096 characters for the access token.")
    if not all(32 < ord(char) < 127 for char in token):
        raise ValueError("Paste only the token. It can't contain spaces, line breaks or special characters.")
    return token


class StaticIpCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    type: str
    host: str
    port: int | str
    username: str | None = None
    password: str | None = None
    token: str | None = None

    clean_label = field_validator("label")(_clean_label)
    clean_type = field_validator("type")(_clean_type)
    clean_host = field_validator("host")(_clean_host)
    clean_port = field_validator("port")(_clean_port)

    @field_validator("username")
    @classmethod
    def check_username(cls, value: str | None) -> str | None:
        return _clean_username(value) or None

    @field_validator("token")
    @classmethod
    def check_token(cls, value: str | None) -> str | None:
        return _clean_token(value) or None

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str | None) -> str | None:
        return _clean_secret(value, "password") or None


class StaticIpUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    type: str | None = None
    host: str | None = None
    port: int | str | None = None
    username: str | None = None
    password: str | None = None
    token: str | None = None

    @field_validator("label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return None if value is None else _clean_label(value)

    @field_validator("type")
    @classmethod
    def check_type(cls, value: str | None) -> str | None:
        return None if value is None else _clean_type(value)

    @field_validator("host")
    @classmethod
    def check_host(cls, value: str | None) -> str | None:
        return None if value is None else _clean_host(value)

    @field_validator("port")
    @classmethod
    def check_port(cls, value: Any) -> int | None:
        return None if value is None else _clean_port(value)

    @field_validator("username")
    @classmethod
    def check_username(cls, value: str | None) -> str | None:
        return None if value is None else (_clean_username(value) or "")

    @field_validator("token")
    @classmethod
    def check_token(cls, value: str | None) -> str | None:
        return _clean_token(value)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str | None) -> str | None:
        return _clean_secret(value, "password") or None


class StaticIpUser(BaseModel):
    id: int
    label: str
    broker: str
    broker_name: str


class StaticIpBrief(BaseModel):
    id: int
    label: str
    type: str
    host: str
    port: int
    exit_ip: str | None
    last_checked_at: datetime | None
    last_latency_ms: int | None
    last_error: str | None


class StaticIpOut(StaticIpBrief):
    username: str | None
    password_set: bool
    token_set: bool
    accounts: list[StaticIpUser]
    created_at: datetime
    updated_at: datetime
