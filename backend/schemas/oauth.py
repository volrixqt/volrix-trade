from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.security.text import clean

from .tokens import Scope, TokenConfirm

MAX_REDIRECT_URIS = 10
MAX_URI_LENGTH = 512
MAX_NAME_LENGTH = 60
MAX_STATE_LENGTH = 2048
LOOPBACK_NAMES = ("localhost",)
DEFAULT_NAME = "MCP client"


def loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def redirect_problem(uri: str) -> str | None:
    if len(uri) > MAX_URI_LENGTH:
        return f"A redirect URI may be at most {MAX_URI_LENGTH} characters."
    if any(ord(char) < 0x21 or ord(char) == 0x7F for char in uri):
        return "A redirect URI can't contain spaces or control characters."
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return f"{uri} isn't a valid URL."
    if port == 0:
        return f"{uri} has no usable port."
    host = (parts.hostname or "").lower()
    if not host:
        return f"{uri} has no host."
    if "#" in uri:
        return "A redirect URI can't have a fragment."
    if parts.username is not None or parts.password is not None:
        return "A redirect URI can't contain a user name or password."
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and loopback(host):
        return None
    if parts.scheme == "http":
        return "Use https for a redirect URI; plain http is allowed only for localhost and 127.0.0.1."
    return "A redirect URI must start with https:// (or http://localhost for apps on this computer)."


class ClientIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    redirect_uris: list[str] = Field(min_length=1, max_length=MAX_REDIRECT_URIS)
    client_name: str | None = Field(None, max_length=1000)

    @field_validator("redirect_uris")
    @classmethod
    def check_redirect_uris(cls, value: list[str]) -> list[str]:
        for uri in value:
            problem = redirect_problem(uri)
            if problem:
                raise ValueError(problem)
        return list(dict.fromkeys(value))

    @field_validator("client_name")
    @classmethod
    def check_name(cls, value: str | None) -> str:
        name = " ".join(clean(value or "").split())[:MAX_NAME_LENGTH].strip()
        return name or DEFAULT_NAME


class ClientOut(BaseModel):
    client_id: str
    client_name: str
    redirect_uris: list[str]
    client_id_issued_at: int
    grant_types: list[str] = ["authorization_code"]
    response_types: list[str] = ["code"]
    token_endpoint_auth_method: str = "none"


class AuthorizeQuery(BaseModel):
    client_id: str = Field("", max_length=64)
    redirect_uri: str = Field("", max_length=MAX_URI_LENGTH)
    response_type: str = Field("", max_length=32)
    state: str = Field("", max_length=MAX_STATE_LENGTH)
    code_challenge: str = Field("", max_length=256)
    code_challenge_method: str = Field("", max_length=16)
    scope: str = Field("", max_length=512)


class AuthorizeIn(AuthorizeQuery, TokenConfirm):
    access: Scope


class AuthorizeOut(BaseModel):
    client_name: str
    redirect_host: str
    requested_scope: Scope | None
    deny: str
    problem: str | None = None


class RedirectOut(BaseModel):
    redirect: str
