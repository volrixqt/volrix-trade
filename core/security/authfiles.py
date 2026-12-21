from __future__ import annotations

import hashlib

from core.messaging import permissions

REDIS_FULL = (permissions.BACKEND, permissions.LEGS, permissions.STREAM, permissions.HISTORY)
REDIS_STRATEGY = permissions.STRATEGY
REDIS_USERS = (*REDIS_FULL, REDIS_STRATEGY)

STRATEGY_READS = (
    "md:bar:*",
    "md:greeks:*",
    "md:straddle:*",
    "md:minute:last",
    "md:backfill:pending:*",
    "strategy:controls:*",
    "strategy:days:*",
)
STRATEGY_WRITES = ("strategy:vars:*", "strategy:continue:*", "strategy:once:*", "md:backfill:first:*")
STRATEGY_COMMANDS = (
    "get",
    "set",
    "del",
    "exists",
    "expire",
    "hget",
    "hgetall",
    "zrange",
    "zrangebyscore",
    "zrevrangebyscore",
    "sadd",
    "smismember",
    "ping",
    "hello",
    "auth",
    "client|setinfo",
    "client|setname",
)


def quoted(values) -> str:
    return ", ".join(f'"{value}"' for value in values)


def nats_user(service: str, password: str) -> list[str]:
    return [
        "    {",
        f'      user: "{service}"',
        f'      password: "{password}"',
        "      permissions: {",
        f"        publish: {{ allow: [{quoted(permissions.publish_allow(service))}] }}",
        f"        subscribe: {{ allow: [{quoted(permissions.subscribe_allow(service))}] }}",
        "        allow_responses: true",
        "      }",
        "    }",
    ]


def nats_authorization(passwords: dict[str, str]) -> str:
    lines = ["authorization {", "  users: ["]
    for service in permissions.SERVICES:
        lines += nats_user(service, passwords[service])
    lines += ["  ]", "}", ""]
    return "\n".join(lines)


def digest(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def redis_rules(service: str) -> str:
    if service in REDIS_FULL:
        return "~* &* +@all"
    keys = [f"%R~{pattern}" for pattern in STRATEGY_READS] + [f"%RW~{pattern}" for pattern in STRATEGY_WRITES]
    commands = [f"+{command}" for command in STRATEGY_COMMANDS]
    return " ".join(["resetchannels", *keys, "-@all", *commands])


def redis_acl(passwords: dict[str, str]) -> str:
    lines = ["user default off resetpass resetkeys resetchannels -@all"]
    for service in REDIS_USERS:
        lines.append(f"user {service} on #{digest(passwords[service])} {redis_rules(service)}")
    return "\n".join(lines) + "\n"


def nats_fingerprint() -> str:
    text = nats_authorization(dict.fromkeys(permissions.SERVICES, ""))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def redis_fingerprint() -> str:
    text = "\n".join(f"{service} {redis_rules(service)}" for service in REDIS_USERS)
    return hashlib.sha256(text.encode()).hexdigest()[:16]
