from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from ...config.settings import settings
from ...database.updates import load_setting

KEY = "domain"
LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
TOP = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")
RESERVED = ("localhost", "local", "internal", "test", "invalid", "example", "lan", "home.arpa")

_linked: str | None = None


def linked() -> str | None:
    return _linked


def remember(domain: str | None) -> None:
    global _linked
    _linked = domain


def public_url() -> str:
    return f"https://{_linked}" if _linked else settings.public_url


def stored(value: dict[str, Any]) -> str | None:
    domain = value.get("domain")
    if not isinstance(domain, str) or not domain:
        return None
    try:
        return clean(domain)
    except ValueError:
        return None


async def load(db: AsyncSession) -> str | None:
    remember(stored(await load_setting(db, KEY)))
    return _linked


def clean(text: str) -> str:
    value = text.strip()
    if not value:
        raise ValueError("Enter a domain, like trade.example.com.")
    if "://" in value:
        value = urlsplit(value).netloc
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in value:
        raise ValueError("Enter only the domain, like trade.example.com.")
    if value.startswith("[") or value.count(":") > 1:
        raise ValueError("Use a domain name, not an IP address.")
    if ":" in value:
        value, port = value.rsplit(":", 1)
        if port not in ("", "443"):
            raise ValueError("Leave out the port. Caddy serves the domain on 443.")
    value = value.rstrip(".").lower()
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        raise ValueError("Use a domain name, not an IP address.")
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("That isn't a valid domain name.") from None
    labels = value.split(".")
    if len(value) > 253 or len(labels) < 2 or not all(LABEL.match(label) for label in labels):
        raise ValueError("That isn't a valid domain name. Use something like trade.example.com.")
    if not TOP.match(labels[-1]):
        raise ValueError("That isn't a valid domain name. Use something like trade.example.com.")
    if any(value == name or value.endswith(f".{name}") for name in RESERVED):
        raise ValueError("Use a public domain. Let's Encrypt can't issue certificates for this one.")
    return value
