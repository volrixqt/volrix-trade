from __future__ import annotations

import base64
import contextlib
import os
import sys
from pathlib import Path

from core.messaging import permissions
from core.security import authfiles, credentials

ENCRYPTION_ENV = "VOLRIX_ENCRYPTION_KEY"
SERVICE_ENV = "VOLRIX_SERVICE_KEY"
FILES = {
    ENCRYPTION_ENV: "/run/volrix/encryption/key",
    SERVICE_ENV: "/run/volrix/service/key",
}
CREATED = "created"
KEPT = "kept"
GIVEN = "given"
UPDATED = "updated"

BUS_DIR_ENV = "VOLRIX_BUS_DIR"
BUS_DIR = "/run/volrix/users"
NATS_AUTH_ENV = "VOLRIX_NATS_AUTH_FILE"
NATS_AUTH = "/run/volrix/nats-auth/authorization.conf"
REDIS_ACL_ENV = "VOLRIX_REDIS_ACL_FILE"
REDIS_ACL = "/run/volrix/redis-auth/users.acl"
PASSWORD_FILES = {credentials.NATS: "nats-password", credentials.REDIS: "redis-password"}
PASSWORD_USERS = {credentials.NATS: permissions.SERVICES, credentials.REDIS: authfiles.REDIS_USERS}
SERVER_FILE_MODE = 0o640

_loaded: dict[str, str] = {}


def path(name: str) -> Path:
    return Path(os.environ.get(f"{name}_FILE") or FILES[name])


def given(name: str) -> str | None:
    return (os.environ.get(name) or "").strip() or None


def stored(name: str) -> str | None:
    target = str(path(name))
    value = _loaded.get(target)
    if value:
        return value
    try:
        value = Path(target).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not value:
        return None
    _loaded[target] = value
    return value


def read(name: str) -> str | None:
    return given(name) or stored(name)


def new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def secret_in(target: Path) -> str | None:
    try:
        return target.read_text().strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def draft_of(target: Path, text: str, mode: int) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    draft = target.with_name(f".{target.name}.{os.getpid()}")
    handle = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(handle, mode)
        os.write(handle, text.encode())
        os.fsync(handle)
    finally:
        os.close(handle)
    return draft


def create_secret(target: Path) -> str:
    if secret_in(target):
        return KEPT
    draft = draft_of(target, new_key() + "\n", 0o600)
    try:
        os.link(draft, target)
    except FileExistsError:
        if secret_in(target):
            return KEPT
        os.replace(draft, target)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(draft)
    return CREATED


def ensure(name: str) -> str:
    if given(name):
        return GIVEN
    if stored(name):
        return KEPT
    return create_secret(path(name))


def bus_dir() -> Path:
    return Path(os.environ.get(BUS_DIR_ENV) or BUS_DIR)


def password_path(service: str, kind: str) -> Path:
    return bus_dir() / service / PASSWORD_FILES[kind]


def nats_auth_path() -> Path:
    return Path(os.environ.get(NATS_AUTH_ENV) or NATS_AUTH)


def redis_acl_path() -> Path:
    return Path(os.environ.get(REDIS_ACL_ENV) or REDIS_ACL)


def ensure_passwords(kind: str) -> tuple[dict[str, str], list[str]]:
    found: dict[str, str] = {}
    created: list[str] = []
    for service in PASSWORD_USERS[kind]:
        target = password_path(service, kind)
        if create_secret(target) == CREATED:
            created.append(service)
        value = secret_in(target)
        if not value:
            raise OSError(f"{target} is empty")
        found[service] = value
    return found, created


def write_derived(target: Path, text: str) -> str:
    try:
        current = target.read_text()
    except (OSError, UnicodeDecodeError):
        current = None
    if current == text:
        if target.stat().st_mode & 0o777 != SERVER_FILE_MODE:
            os.chmod(target, SERVER_FILE_MODE)
        return KEPT
    draft = draft_of(target, text, SERVER_FILE_MODE)
    try:
        os.replace(draft, target)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(draft)
    return CREATED if current is None else UPDATED


def report(name: str, outcome: str) -> str:
    if outcome == GIVEN:
        return f"{name} comes from the env file."
    if outcome == KEPT:
        return f"{name} is in {path(name)}."
    line = f"Created {name} in {path(name)}."
    if name == ENCRYPTION_ENV:
        line += (
            " It encrypts the saved broker credentials, so keep a copy:"
            " docker compose run --rm --no-deps keys cat " + str(path(name))
        )
    return line


def report_passwords(kind: str, created: list[str]) -> str:
    name = credentials.NAMES[kind]
    users = ", ".join(PASSWORD_USERS[kind])
    if not created:
        return f"{name} passwords are in {bus_dir()} ({users})."
    if len(created) == len(PASSWORD_USERS[kind]):
        return f"Created the {name} passwords in {bus_dir()} ({users})."
    return f"Created the {name} password of {', '.join(created)} in {bus_dir()}; the others were kept ({users})."


def report_derived(what: str, target: Path, outcome: str, server: str) -> str:
    if outcome == KEPT:
        return f"{what[:1].upper()}{what[1:]} is in {target}."
    if outcome == CREATED:
        return f"Created {what} in {target}."
    return (
        f"Updated {what} in {target}. {server} reads it when it starts: "
        f"docker compose restart {server} if this run doesn't recreate it."
    )


def bus() -> list[str]:
    nats_passwords, nats_created = ensure_passwords(credentials.NATS)
    redis_passwords, redis_created = ensure_passwords(credentials.REDIS)
    nats_outcome = write_derived(nats_auth_path(), authfiles.nats_authorization(nats_passwords))
    redis_outcome = write_derived(redis_acl_path(), authfiles.redis_acl(redis_passwords))
    return [
        report_passwords(credentials.NATS, nats_created),
        report_passwords(credentials.REDIS, redis_created),
        report_derived("the NATS users and permissions file", nats_auth_path(), nats_outcome, "nats"),
        report_derived("the Redis users file", redis_acl_path(), redis_outcome, "redis"),
    ]


def main() -> int:
    for name in FILES:
        try:
            outcome = ensure(name)
        except OSError as exc:
            print(
                f"Couldn't create {name} in {path(name)} ({exc.strerror or type(exc).__name__}). "
                "Rebuild the images (docker compose up -d --build), or set the key in the env file.",
                file=sys.stderr,
            )
            return 1
        print(report(name, outcome))
    try:
        lines = bus()
    except OSError as exc:
        print(
            f"Couldn't write the NATS and Redis users in {bus_dir()}, {nats_auth_path().parent} and "
            f"{redis_acl_path().parent} ({exc.strerror or exc}). "
            "Rebuild the images (docker compose up -d --build).",
            file=sys.stderr,
        )
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
