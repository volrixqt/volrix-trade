from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from .capabilities import QUOTE_BATCH, Window, quote_windows

HEADROOM = 0.85


@dataclass(frozen=True)
class QuoteItem:
    key: str
    segment: str
    token: int
    symbol: str | None = None
    broker_token: str | None = None
    exchange: str | None = None


Fetch = Callable[[Sequence[QuoteItem]], Awaitable[dict[str, Decimal]]]


class Pacer:
    def __init__(
        self,
        windows: Iterable[Window],
        *,
        headroom: float = HEADROOM,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.windows = tuple(_effective(window, headroom) for window in windows)
        self.clock = clock
        self.sleep = sleep
        self._history = [deque() for _ in self.windows]
        self._lock = asyncio.Lock()
        self.calls = 0
        self.broker: str | None = None

    @classmethod
    def for_broker(cls, broker: str, **kwargs) -> Pacer:
        pacer = cls(quote_windows(broker), **kwargs)
        pacer.broker = broker
        return pacer

    def wait_time(self) -> float:
        now = self.clock()
        wait = 0.0
        for window, history in zip(self.windows, self._history, strict=True):
            while history and history[0] <= now - window.seconds:
                history.popleft()
            if len(history) >= window.limit:
                wait = max(wait, history[len(history) - window.limit] + window.seconds - now)
        return wait

    async def acquire(self) -> None:
        async with self._lock:
            while (wait := self.wait_time()) > 0:
                await self.sleep(wait)
            now = self.clock()
            for history in self._history:
                history.append(now)
            self.calls += 1


def _effective(window: Window, headroom: float) -> Window:
    allowed = math.floor(window.limit * headroom + 1e-9)
    if allowed >= 1:
        return Window(allowed, window.seconds)
    return Window(1, window.seconds / (window.limit * headroom))


def batches[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    size = max(1, size)
    return [items[i : i + size] for i in range(0, len(items), size)]


async def paced_prices(
    broker: str, items: Sequence[QuoteItem], fetch: Fetch, pacer: Pacer | None = None
) -> dict[str, Decimal]:
    prices: dict[str, Decimal] = {}
    unique = list({item.key: item for item in items}.values())
    for chunk in batches(unique, QUOTE_BATCH[broker]):
        if pacer is not None:
            await pacer.acquire()
        prices.update(await fetch(chunk))
    return prices


def positive(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        price = Decimal(str(value))
    except ArithmeticError:
        return None
    return price if price.is_finite() and price > 0 else None
