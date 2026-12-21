from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal

from brokers.shared.orders import OrderAdapter

from ..orders.ratelimit import RateBudget
from .orders import Child


@dataclass
class Account:
    id: int
    broker: str
    adapter: OrderAdapter
    limits: RateBudget
    needs_trade_book: bool
    tracked: dict[str, Child] = field(default_factory=dict)
    trades_due: dict[str, Child] = field(default_factory=dict)
    poller: asyncio.Task | None = None
    failures: int = 0
    leverage: dict[str, tuple[Decimal, float]] = field(default_factory=dict)
    leverage_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    used_at: float | None = None
    warmed: bool = False
    delayed: str | None = None
    delay_logged_at: float | None = None
    trades_read_at: float | None = None
