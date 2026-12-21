from __future__ import annotations

import dataclasses
import inspect
from functools import cache
from typing import Any
from urllib.parse import quote, quote_plus

from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS, BrokerError, Session

from ...config.settings import settings
from ...database import accounts as queries
from ..access.crypto import Vault, VaultError

MASK = "•••"
MIN_SECRET = 6
MIN_TAIL = 4
CUT_AT = (80, 300, 500)
NOT_SECRET = frozenset({"refresh_expires_at"})
KEYS = ("key", "app")
TEXT_FIELDS = ("message", "notice", "reason")

_known: dict[int, tuple[tuple[str | None, str | None], tuple[str, ...]]] = {}


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() if key not in NOT_SECRET for text in _strings(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings(item)]
    return []


def _forms(value: str) -> set[str]:
    value = value.strip()
    if len(value) < MIN_SECRET or value.lower().startswith(("http://", "https://")):
        return set()
    return {form for form in (value, " ".join(value.split()), quote(value, safe=""), quote_plus(value)) if form}


def secret_values(broker: str, credentials: Any = None, session: Any = None) -> tuple[str, ...]:
    fields = BROKERS[broker].spec.fields if broker in BROKERS else ()
    public = {field.key for field in fields if not field.secret and not any(word in field.key for word in KEYS)}
    found: list[str] = []
    if isinstance(credentials, dict):
        found += [text for key, item in credentials.items() if key not in public for text in _strings(item)]
    if isinstance(session, Session):
        found += _strings([session.access_token, session.refresh_token, session.extra])
    elif isinstance(session, dict):
        found += _strings(session)
    forms = {form for value in found for form in _forms(value)}
    return tuple(sorted(forms, key=len, reverse=True))


def scrub(text: Any, secrets: tuple[str, ...]) -> Any:
    if not isinstance(text, str) or not text or not secrets:
        return text
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, MASK)
    if len(text) not in CUT_AT:
        return text
    for secret in secrets:
        for size in range(min(len(secret) - 1, len(text)), MIN_TAIL - 1, -1):
            if text.endswith(secret[:size]):
                return text[:-size] + MASK
    return text


def scrub_any(value: Any, secrets: tuple[str, ...]) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, dict):
        return {key: scrub_any(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_any(item, secrets) for item in value]
    return value


def scrub_error(exc: BrokerError, secrets: tuple[str, ...]) -> None:
    if not secrets:
        return
    exc.message = scrub(exc.message, secrets)
    exc.args = (exc.message,)
    exc.body = scrub_any(exc.body, secrets)
    if exc.reply is not None:
        exc.reply = dataclasses.replace(
            exc.reply, code=scrub(exc.reply.code, secrets), message=scrub(exc.reply.message, secrets)
        )


def scrub_result(result: Any, secrets: tuple[str, ...]) -> Any:
    if not secrets or not dataclasses.is_dataclass(result) or isinstance(result, type):
        return result
    changes = {
        name: scrub(getattr(result, name), secrets)
        for name in TEXT_FIELDS
        if isinstance(getattr(result, name, None), str)
    }
    changes = {name: value for name, value in changes.items() if value != getattr(result, name)}
    return dataclasses.replace(result, **changes) if changes else result


def _called_with(broker: str, args: tuple, kwargs: dict) -> tuple[str, ...]:
    values = (*args, *kwargs.values())
    credentials = next((value for value in values if isinstance(value, dict)), None)
    session = next((value for value in values if isinstance(value, Session)), None)
    return secret_values(broker, credentials, session)


class Scrubbing:
    __slots__ = ("_client", "_broker")

    def __init__(self, client: Any, broker: str) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_broker", broker)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not inspect.iscoroutinefunction(value):
            return value
        broker = self._broker

        async def call(*args: Any, **kwargs: Any) -> Any:
            secrets = _called_with(broker, args, kwargs)
            try:
                result = await value(*args, **kwargs)
            except BrokerError as exc:
                scrub_error(exc, secrets)
                raise
            return scrub_result(result, secrets)

        return call

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._client, name, value)

    def __repr__(self) -> str:
        return f"Scrubbing({self._client!r})"


@cache
def _vault() -> Vault | None:
    try:
        return Vault(settings.encryption_key)
    except VaultError:
        return None


async def account_secrets(db: AsyncSession, account_id: int | None) -> tuple[str, ...]:
    vault = _vault()
    account = await queries.account_by_id(db, account_id) if account_id is not None and vault else None
    if account is None:
        return ()
    sealed = (account.credentials, account.session)
    known = _known.get(account.id)
    if known is not None and known[0] == sealed:
        return known[1]
    try:
        credentials = vault.decrypt(account.credentials) if account.credentials else {}
        session = vault.decrypt(account.session) if account.session else {}
    except VaultError:
        return ()
    values = secret_values(account.broker, credentials, session)
    if len(_known) > 2000:
        _known.clear()
    _known[account.id] = (sealed, values)
    return values
