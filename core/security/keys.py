from __future__ import annotations

from functools import cache

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.security import keystore

SERVICE_ENV = keystore.SERVICE_ENV
SALT = b"volrix-live service keys v1"


class MissingKey(RuntimeError):
    pass


def master() -> bytes | None:
    value = keystore.read(SERVICE_ENV)
    return value.encode() if value else None


def available() -> bool:
    return master() is not None


@cache
def _derive(secret: bytes, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=SALT, info=purpose.encode()).derive(secret)


def derive(purpose: str) -> bytes:
    secret = master()
    if secret is None:
        raise MissingKey(
            f"{SERVICE_ENV} isn't set and {keystore.path(SERVICE_ENV)} has no key, so this service can't "
            "sign or read messages from the other Volrix services. Start it with docker compose (its keys "
            f"service creates the key), or set {SERVICE_ENV}."
        )
    return _derive(secret, purpose)
