from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from .values import as_float

LIMIT_PREFIX = "limit-"
CLOSES_UID = f"{LIMIT_PREFIX}closes"
MAX_LOSS = "max_loss"
MAX_PROFIT = "max_profit"
TODAY = "today"
ENTRY = "entry"
COUNT_FROM = (TODAY, ENTRY)
LIMIT_NAMES = {MAX_LOSS: "max loss", MAX_PROFIT: "max target"}


def limit_uid(account_id: int) -> str:
    return f"{LIMIT_PREFIX}{account_id}"


def _positive(value: Any) -> float | None:
    number = as_float(value)
    return number if number is not None and 0 < number < float("inf") else None


def _halt(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or value.get("kind") not in LIMIT_NAMES or not value.get("day"):
        return None
    return copy.deepcopy(value)


@dataclass
class AccountLimit:
    account_id: int
    max_loss: float | None = None
    max_profit: float | None = None
    currency: str = "INR"
    usd_inr: float = 80.0
    count_from: str = TODAY
    halt: dict[str, Any] | None = None
    offset_day: str | None = None
    offsets: dict[str, float] = field(default_factory=dict)
    breach: str | None = None
    breach_since_ms: int = 0
    exit_retries: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.max_loss is not None or self.max_profit is not None

    def configure(self, data: dict[str, Any]) -> bool:
        before = (self.max_loss, self.max_profit, self.currency, self.usd_inr, self.count_from)
        self.max_loss = _positive(data.get("max_loss"))
        self.max_profit = _positive(data.get("max_profit"))
        self.currency = "USD" if data.get("currency") == "USD" else "INR"
        self.usd_inr = _positive(data.get("usd_inr")) or self.usd_inr
        self.count_from = ENTRY if data.get("count_from") == ENTRY else TODAY
        return before != (self.max_loss, self.max_profit, self.currency, self.usd_inr, self.count_from)

    def breached(self, pnl: float) -> str | None:
        if self.max_loss is not None and pnl <= -self.max_loss:
            return MAX_LOSS
        if self.max_profit is not None and pnl >= self.max_profit:
            return MAX_PROFIT
        return None

    def factor(self, currency: str) -> float:
        if currency == self.currency:
            return 1.0
        return self.usd_inr if currency == "USD" else 1 / self.usd_inr

    def snapshot(self) -> dict[str, Any]:
        return {
            "uid": limit_uid(self.account_id),
            "account_id": self.account_id,
            "max_loss": self.max_loss,
            "max_profit": self.max_profit,
            "currency": self.currency,
            "usd_inr": self.usd_inr,
            "count_from": self.count_from,
            "halt": copy.deepcopy(self.halt),
            "offset_day": self.offset_day,
            "offsets": dict(self.offsets),
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> AccountLimit:
        limit = cls(account_id=int(data["account_id"]))
        limit.configure(data)
        limit.halt = _halt(data.get("halt"))
        limit.offset_day = str(data["offset_day"]) if data.get("offset_day") else None
        offsets = data.get("offsets") if isinstance(data.get("offsets"), dict) else {}
        limit.offsets = {name: value for name in COUNT_FROM if (value := as_float(offsets.get(name))) is not None}
        return limit
