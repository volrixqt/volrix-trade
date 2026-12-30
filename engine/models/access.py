from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brokers.network.route import Route
from brokers.shared.base import Session


class AccountUnavailable(Exception):
    def __init__(self, message: str, kind: str = "unavailable"):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Access:
    broker: str
    credentials: dict[str, str]
    session: Session
    route: Route | None = None
    settings: dict[str, Any] = field(default_factory=dict)
    same_login: tuple[int, ...] = ()


class CredentialSource:
    async def get(self, account_id: int) -> Access:
        raise NotImplementedError

    def invalidate(self, account_id: int) -> None:
        pass
