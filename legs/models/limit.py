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
MOVED_NAMES = {MAX_LOSS: "moved stop", MAX_PROFIT: "moved target"}


def limit_uid(account_id: int) -> str:
    return f"{LIMIT_PREFIX}{account_id}"


def _positive(value: Any) -> float | None:
    number = as_float(value)
    return number if number is not None and 0 < number < float("inf") else None


def _level(value: Any) -> float | None:
    number = as_float(value)
    return number if number is not None and abs(number) < float("inf") else None


def limit_name(kind: str, moved: Any) -> str:
    return (MOVED_NAMES if moved else LIMIT_NAMES)[kind]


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
    # P&L levels that replace the limits for one day only, so a stop moved into profit can't close the account the
    # next morning, when the day's P&L starts again from zero.
    moved_day: str | None = None
    moved_stop: float | None = None
    moved_target: float | None = None
    halt: dict[str, Any] | None = None
    offset_day: str | None = None
    offsets: dict[str, float] = field(default_factory=dict)
    reset_uids: list[str] = field(default_factory=list)
    breach: str | None = None
    breach_since_ms: int = 0

    def _settings(self) -> tuple[Any, ...]:
        return (
            self.max_loss,
            self.max_profit,
            self.currency,
            self.usd_inr,
            self.count_from,
            self.moved_day,
            self.moved_stop,
            self.moved_target,
        )

    def level(self, kind: str, day: str) -> tuple[float | None, bool]:
        """The P&L at which this side closes the account that day, and whether it was moved for the day."""
        moved = self.moved_stop if kind == MAX_LOSS else self.moved_target
        if moved is not None and self.moved_day == day:
            return moved, True
        if kind == MAX_LOSS:
            return (None if self.max_loss is None else -self.max_loss), False
        return self.max_profit, False

    def active(self, day: str) -> bool:
        return any(self.level(kind, day)[0] is not None for kind in LIMIT_NAMES)

    def configure(self, data: dict[str, Any]) -> bool:
        before, kept_in = self._settings(), self.currency
        self.max_loss = _positive(data.get("max_loss"))
        self.max_profit = _positive(data.get("max_profit"))
        self.currency = "USD" if data.get("currency") == "USD" else "INR"
        self.usd_inr = _positive(data.get("usd_inr")) or self.usd_inr
        rate = self.factor(kept_in)
        self.offsets = {name: value * rate for name, value in self.offsets.items()}
        self.count_from = ENTRY if data.get("count_from") == ENTRY else TODAY
        self.moved_stop = _level(data.get("moved_stop"))
        self.moved_target = _level(data.get("moved_target"))
        moved = self.moved_stop is not None or self.moved_target is not None
        self.moved_day = str(data["moved_day"]) if moved and data.get("moved_day") else None
        return before != self._settings()

    def breached(self, pnl: float, day: str) -> str | None:
        stop, target = self.level(MAX_LOSS, day)[0], self.level(MAX_PROFIT, day)[0]
        if stop is not None and pnl <= stop:
            return MAX_LOSS
        if target is not None and pnl >= target:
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
            "moved_day": self.moved_day,
            "moved_stop": self.moved_stop,
            "moved_target": self.moved_target,
            "halt": copy.deepcopy(self.halt),
            "offset_day": self.offset_day,
            "offsets": dict(self.offsets),
            "reset_uids": list(self.reset_uids),
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> AccountLimit:
        limit = cls(account_id=int(data["account_id"]))
        limit.configure(data)
        limit.halt = _halt(data.get("halt"))
        limit.offset_day = str(data["offset_day"]) if data.get("offset_day") else None
        offsets = data.get("offsets") if isinstance(data.get("offsets"), dict) else {}
        limit.offsets = {name: value for name in COUNT_FROM if (value := as_float(offsets.get(name))) is not None}
        limit.reset_uids = [str(uid) for uid in data.get("reset_uids") or []]
        return limit
