from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from core.messaging import permissions

log = logging.getLogger("volrix.security")

USER_ENV = "VOLRIX_BUS_USER"
NATS = "nats"
REDIS = "redis"
FILES = {NATS: "/run/volrix/bus/nats-password", REDIS: "/run/volrix/bus/redis-password"}
FILE_ENVS = {NATS: "VOLRIX_NATS_PASSWORD_FILE", REDIS: "VOLRIX_REDIS_PASSWORD_FILE"}
NAMES = {NATS: "NATS", REDIS: "Redis"}
REFUSALS = ("authorization violation", "authentication timeout", "wrongpass", "noauth", "invalid username-password")

_loaded: dict[str, str] = {}
_warned: set[str] = set()


class MissingCredentials(SystemExit):
    pass


def user() -> str | None:
    return (os.environ.get(USER_ENV) or "").strip() or None


def path(kind: str) -> Path:
    return Path(os.environ.get(FILE_ENVS[kind]) or FILES[kind])


def password(kind: str) -> str:
    target = str(path(kind))
    value = _loaded.get(target)
    if value:
        return value
    try:
        value = Path(target).read_text().strip()
    except (OSError, UnicodeDecodeError):
        value = ""
    if not value:
        raise MissingCredentials(
            f"{USER_ENV} is {user()!r} but {target} has no {NAMES[kind]} password, so this service can't "
            f"connect to {NAMES[kind]}. Start it with docker compose (its keys service creates the password "
            f"and the service mounts it), or unset {USER_ENV} to connect without a user for local development."
        )
    _loaded[target] = value
    return value


def open_bus(kind: str) -> None:
    if kind in _warned:
        return
    _warned.add(kind)
    log.warning(
        "%s isn't set: connecting to %s without a user or password. That is for local development and "
        "tests; docker compose sets it for every service.",
        USER_ENV,
        NAMES[kind],
    )


def nats_options() -> dict[str, Any]:
    name = user()
    if name is None:
        open_bus(NATS)
        return {}
    return {"user": name, "password": password(NATS), "inbox_prefix": permissions.inbox_prefix(name)}


def redis_options() -> dict[str, Any]:
    name = user()
    if name is None:
        open_bus(REDIS)
        return {}
    from redis.credentials import UsernamePasswordCredentialProvider

    return {"credential_provider": UsernamePasswordCredentialProvider(name, password(REDIS))}


def check(*kinds: str) -> None:
    if user() is None:
        return
    for kind in kinds or tuple(FILES):
        password(kind)


def public_url(url: str | None) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return "(unreadable address)"
    if "@" not in parts.netloc:
        return url
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit((parts.scheme, f"{host}{port}", parts.path, "", ""))


def reason(exc: BaseException) -> str:
    text = str(exc).lower()
    if any(mark in text for mark in REFUSALS):
        return (
            f"the server refused user {user() or 'none'!r}: run docker compose up -d so the keys service "
            "writes the passwords and NATS and Redis start with them"
        )
    return type(exc).__name__
