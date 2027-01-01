from __future__ import annotations

import copy
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .order import LegOrder
from .states import EXIT_SIDE, STOP
from .values import as_float


def _average(pairs: Iterable[tuple[int, float | None]]) -> float | None:
    total = 0
    value = 0.0
    for lots, price in pairs:
        if lots and price is not None:
            total += lots
            value += lots * price
    return round(value / total, 4) if total else None


@dataclass
class LegAccount:
    account_id: int
    multiplier: int
    lots: int
    leverage: str | None = None
    orders: list[LegOrder] = field(default_factory=list)
    error: str | None = None
    exit_goal: int = 0
    closed_out: bool = False
    exit_failed: bool = False
    market_exit: bool = False
    flat_lots: int = 0
    flat_price: float | None = None
    flat_at: str | None = None
    flat_mark: float | None = None
    entry_tries: int = 0
    exit_tries: int = 0
    stopped: bool = False
    stop_watching: bool = False
    stop_rejects: int = 0
    stop_cancels: int = 0
    stop_retry_at_ms: int | None = None
    exit_due_ms: int | None = None
    broker_mismatch: dict[str, Any] | None = None
    levels: dict[str, Any] | None = None
    # Set to the limit's hit while the account is stopped: the limit closed this, its one exit failed, the user
    # took over by hand. limit_wait says what the exit still waits for.
    limit_exit: str | None = None
    limit_failed: str | None = None
    hand_exit: str | None = None
    limit_wait: str | None = None

    @property
    def level_out(self) -> bool:
        return bool(self.levels and self.levels.get("exit_reason"))

    def entries(self) -> list[LegOrder]:
        return [o for o in self.orders if o.kind == "entry"]

    def exits(self) -> list[LegOrder]:
        return [o for o in self.orders if o.kind == "exit"]

    def stops(self) -> list[LegOrder]:
        return [o for o in self.orders if o.kind == STOP]

    def live_stops(self) -> list[LegOrder]:
        return [o for o in self.orders if o.kind == STOP and not o.final]

    @property
    def entered(self) -> int:
        return sum(o.filled for o in self.orders if o.kind == "entry")

    @property
    def exit_fills(self) -> int:
        return sum(o.filled for o in self.orders if o.kind in EXIT_SIDE)

    @property
    def flat(self) -> int:
        return max(0, min(self.flat_lots, self.entered - self.exit_fills))

    @property
    def exited(self) -> int:
        return self.exit_fills + self.flat

    @property
    def held(self) -> int:
        return max(self.entered - self.exited, 0)

    @property
    def pending_entry(self) -> int:
        return sum(o.pending for o in self.orders if o.kind == "entry")

    @property
    def pending_exit(self) -> int:
        return sum(o.pending for o in self.orders if o.kind == "exit")

    @property
    def busy(self) -> bool:
        return any(not o.final for o in self.orders)

    @property
    def taken_over(self) -> bool:
        return any(o.adopted and (o.filled or not o.final) for o in self.exits())

    def stuck_cancels(self) -> list[LegOrder]:
        return [o for o in self.orders if o.cancel_stuck and not o.final]

    @property
    def entry_avg(self) -> float | None:
        return _average((o.filled, o.average_price) for o in self.orders if o.kind == "entry")

    @property
    def exit_avg(self) -> float | None:
        pairs = [(o.filled, o.average_price) for o in self.orders if o.kind in EXIT_SIDE]
        pairs.append((self.flat, self.flat_price))
        return _average(pairs)

    def status(self, done: bool) -> str:
        if self.exit_failed:
            return "exit_failed"
        if any(not o.final for o in self.orders if o.kind == "exit"):
            return "exiting"
        if (done or self.closed_out) and self.live_stops():
            return "exiting"
        if any(not o.final for o in self.orders if o.kind == "entry"):
            return "entering"
        if self.held > 0:
            return "open"
        if self.entered > 0:
            return "closed"
        if self.error or (not done and not self.closed_out):
            return "failed"
        return "closed"

    def pnl(self, sign: int, lot_size: int | float, digits: int = 2) -> float | None:
        if self.entered == 0 or self.held > 0 or self.busy or self.exit_fills > self.entered:
            return None
        if self.flat and self.flat_price is None:
            return None
        entry, exit_ = self.entry_avg, self.exit_avg
        if entry is None or exit_ is None:
            return None
        return round((exit_ - entry) * self.exited * lot_size * sign, digits)

    def stop_state(self, on: bool, done: bool) -> str:
        live = self.live_stops()
        if live:
            order = live[-1]
            if order.cancel == "chase":
                return "chasing"
            if order.cancel == "replace" or (order.cancel is None and not order.placed):
                return "placing"
            return "working"
        if self.stop_watching:
            return "watching"
        if self.stopped or (self.stops() and (done or self.held == 0)):
            return "done"
        if on and not done and not self.closed_out and (self.held > 0 or self.pending_entry > 0):
            return "placing"
        return "none"

    def snapshot(
        self, done: bool, sign: int, lot_size: int | float, stops_on: bool = False, digits: int = 2
    ) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "multiplier": self.multiplier,
            "leverage": self.leverage,
            "lots": self.lots,
            "status": self.status(done),
            "entered": self.entered,
            "entry_avg": self.entry_avg,
            "exited": self.exited,
            "exit_avg": self.exit_avg,
            "pnl": self.pnl(sign, lot_size, digits),
            "error": self.error,
            "orders": [o.snapshot() for o in self.orders],
            "exit_goal": self.exit_goal,
            "closed_out": self.closed_out,
            "exit_failed": self.exit_failed,
            "market_exit": self.market_exit,
            "flat_lots": self.flat_lots,
            "flat_price": self.flat_price,
            "flat_at": self.flat_at,
            "flat_mark": self.flat_mark,
            "entry_tries": self.entry_tries,
            "exit_tries": self.exit_tries,
            "stop_state": self.stop_state(stops_on, done),
            "stopped": self.stopped,
            "stop_watching": self.stop_watching,
            "stop_rejects": self.stop_rejects,
            "stop_cancels": self.stop_cancels,
            "stop_retry_at_ms": self.stop_retry_at_ms,
            "exit_due_ms": self.exit_due_ms,
            "broker_mismatch": copy.deepcopy(self.broker_mismatch),
            "levels": copy.deepcopy(self.levels),
            "limit_exit": self.limit_exit,
            "limit_failed": self.limit_failed,
            "hand_exit": self.hand_exit,
            "limit_wait": self.limit_wait,
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> LegAccount:
        return cls(
            account_id=int(data["account_id"]),
            multiplier=int(data.get("multiplier") or 1),
            lots=int(data.get("lots") or 0),
            leverage=data.get("leverage") or None,
            orders=[LegOrder.from_snapshot(o) for o in data.get("orders") or []],
            error=data.get("error"),
            exit_goal=int(data.get("exit_goal") or 0),
            closed_out=bool(data.get("closed_out")),
            exit_failed=bool(data.get("exit_failed") or data.get("status") == "exit_failed"),
            market_exit=bool(data.get("market_exit")),
            flat_lots=int(data.get("flat_lots") or 0),
            flat_price=as_float(data.get("flat_price")),
            flat_at=data.get("flat_at"),
            flat_mark=as_float(data.get("flat_mark")),
            entry_tries=int(data.get("entry_tries") or 0),
            exit_tries=int(data.get("exit_tries") or 0),
            stopped=bool(data.get("stopped")),
            stop_watching=bool(data.get("stop_watching")),
            stop_rejects=int(data.get("stop_rejects") or 0),
            stop_cancels=int(data.get("stop_cancels") or 0),
            stop_retry_at_ms=data.get("stop_retry_at_ms"),
            exit_due_ms=data.get("exit_due_ms"),
            broker_mismatch=copy.deepcopy(data["broker_mismatch"])
            if isinstance(data.get("broker_mismatch"), dict)
            else None,
            levels=copy.deepcopy(data["levels"]) if isinstance(data.get("levels"), dict) else None,
            limit_exit=data.get("limit_exit") or None,
            limit_failed=data.get("limit_failed") or None,
            hand_exit=data.get("hand_exit") or None,
            limit_wait=data.get("limit_wait") or None,
        )
