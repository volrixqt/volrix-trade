from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import math
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from brokers.shared.capabilities import CATEGORIES, RateLimits, Window

CANCEL = 0
PLACE = 1
POLL_RESERVE = 0.5
PACE_FROM = 0.25
PACE_FULL = 0.5
PACE_RESERVE = 0.1
PACE_SCAN = 32


def pace_points(start: int, used: int) -> list[int]:
    if start >= used:
        return []
    points = list(range(start, min(used, start + PACE_SCAN)))
    step = PACE_SCAN
    while start + step < used:
        points.append(start + step)
        step *= 2
    if points[-1] != used - 1:
        points.append(used - 1)
    return points


@dataclass(frozen=True)
class Pace:
    gap: float = 0.0
    full: bool = False
    window: int | None = None
    used: int = 0


class Clock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(seconds, 0))

    async def wait(self, event: asyncio.Event, timeout: float | None) -> None:
        if timeout is None:
            await event.wait()
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout)


class FakeClock(Clock):
    def __init__(self, start: float = 1_000.0):
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += max(seconds, 0)
        await asyncio.sleep(0)

    async def wait(self, event: asyncio.Event, timeout: float | None) -> None:
        if timeout is None or event.is_set():
            await event.wait()
            return
        self.t += timeout
        await asyncio.sleep(0)


def effective(windows: Iterable[Window], headroom: float) -> tuple[Window, ...]:
    out = []
    for window in windows:
        allowed = math.floor(window.limit * headroom + 1e-9)
        if allowed >= 1:
            out.append(Window(allowed, window.seconds))
        else:
            out.append(Window(1, window.seconds / (window.limit * headroom)))
    return tuple(out)


class Limiter:
    def __init__(
        self,
        name: str,
        windows: Iterable[Window],
        *,
        headroom: float = 0.85,
        clock: Clock | None = None,
    ):
        self.name = name
        self.limits = tuple(windows)
        self.windows = effective(self.limits, headroom)
        self.clock = clock or Clock()
        self._history = [deque() for _ in self.windows]
        self._queue: list[tuple[int, int]] = []
        self._seq = itertools.count()
        self._changed = asyncio.Event()
        self._blocked_until = 0.0
        self.calls = 0

    def _prune(self, now: float) -> None:
        for window, history in zip(self.windows, self._history, strict=True):
            while history and history[0] <= now - window.seconds:
                history.popleft()

    def wait_time(self, now: float | None = None) -> float:
        now = self.clock.now() if now is None else now
        self._prune(now)
        wait = max(self._blocked_until - now, 0.0)
        for window, history in zip(self.windows, self._history, strict=True):
            if len(history) >= window.limit:
                wait = max(wait, history[len(history) - window.limit] + window.seconds - now)
        return wait

    def binding(self, now: float | None = None) -> int | None:
        now = self.clock.now() if now is None else now
        self._prune(now)
        found, longest = None, 0.0
        for n, (window, history) in enumerate(zip(self.windows, self._history, strict=True)):
            if len(history) >= window.limit:
                wait = history[len(history) - window.limit] + window.seconds - now
                if wait > longest:
                    found, longest = n, wait
        return found

    @property
    def last(self) -> float | None:
        return max((history[-1] for history in self._history if history), default=None)

    def pace(self, now: float | None = None, longer_than: float = 0.0, since: float | None = None) -> Pace:
        now = self.clock.now() if now is None else now
        self._prune(now)
        since = now if since is None else since
        best = Pace()
        full = False
        for n, (window, history) in enumerate(zip(self.windows, self._history, strict=True)):
            if window.seconds <= longer_than:
                continue
            used = len(history)
            share = used / window.limit
            if share < PACE_FROM:
                continue
            left = window.limit - max(1, math.ceil(window.limit * PACE_RESERVE)) - used
            spread = window.seconds / window.limit
            for j in pace_points(max(0, -left), used):
                spread = max(spread, (history[j] + window.seconds - since) / (left + j + 1))
            gap = min(1.0, (share - PACE_FROM) / (PACE_FULL - PACE_FROM)) * spread
            full = full or share >= PACE_FULL
            if best.window is None or gap > best.gap:
                best = Pace(gap, False, n, used)
        return Pace(best.gap, full, best.window, best.used)

    @property
    def queued(self) -> int:
        return len(self._queue)

    def _record(self, now: float) -> None:
        self.calls += 1
        for history in self._history:
            history.append(now)

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def acquire(
        self,
        priority: int = PLACE,
        on_delay: Callable[[float, int], None] | None = None,
        *,
        waiting: Callable[[float, float], None] | None = None,
        every: float = 30.0,
    ) -> float:
        ticket = (priority, next(self._seq))
        heapq.heappush(self._queue, ticket)
        self._notify()
        start = beat = self.clock.now()
        told = False
        try:
            while True:
                now = self.clock.now()
                head = self._queue[0] == ticket
                wait = self.wait_time(now) if head else None
                if head and wait <= 0:
                    heapq.heappop(self._queue)
                    self._record(now)
                    self._notify()
                    return now - start
                if not told and on_delay is not None:
                    told = True
                    ahead = sum(1 for t in self._queue if t < ticket)
                    on_delay(wait if wait is not None else self.wait_time(now), ahead)
                if waiting is not None:
                    if now - beat >= every:
                        beat = now
                        waiting(wait if wait is not None else self.wait_time(now), now - start)
                    wait = every if wait is None else min(wait, every)
                await self.clock.wait(self._changed, wait)
        except BaseException:
            if ticket in self._queue:
                self._queue.remove(ticket)
                heapq.heapify(self._queue)
                self._notify()
            raise

    def can_try(self, reserve: float = POLL_RESERVE) -> bool:
        if self._queue:
            return False
        now = self.clock.now()
        self._prune(now)
        if now < self._blocked_until:
            return False
        for window, history in zip(self.windows, self._history, strict=True):
            if len(history) + 1 > max(1, math.floor(window.limit * (1 - reserve))):
                return False
        return True

    def try_acquire(self, reserve: float = POLL_RESERVE) -> bool:
        if not self.can_try(reserve):
            return False
        self._record(self.clock.now())
        return True

    def unrecord(self) -> None:
        self.calls -= 1
        for history in self._history:
            if history:
                history.pop()
        self._notify()

    def backoff(self, seconds: float) -> None:
        self._blocked_until = max(self._blocked_until, self.clock.now() + seconds)
        self._notify()


class RateBudget:
    def __init__(self, name: str, limits: RateLimits, *, headroom: float = 0.85, clock: Clock | None = None):
        self.clock = clock or Clock()
        self.categories = {
            category: Limiter(
                f"{name} {category}", limits.windows(category), headroom=headroom, clock=self.clock
            )
            for category in CATEGORIES
        }
        self.wide = (
            Limiter(f"{name} all calls", limits.broker_wide, headroom=headroom, clock=self.clock)
            if limits.broker_wide
            else None
        )

    def __getitem__(self, category: str) -> Limiter:
        return self.categories[category]

    async def acquire(
        self, category: str, priority: int = PLACE, on_delay: Callable[[float, int], None] | None = None
    ) -> float:
        told = False

        def once(wait: float, ahead: int) -> None:
            nonlocal told
            if not told and on_delay is not None:
                told = True
                on_delay(wait, ahead)

        waited = await self.categories[category].acquire(priority, once)
        if self.wide is not None:
            waited += await self.wide.acquire(priority, once)
        return waited

    async def acquire_read(
        self,
        category: str,
        reserve: float = POLL_RESERVE,
        *,
        within: float | None = None,
        waiting: Callable[[float, float], None] | None = None,
    ) -> bool:
        limiter = self.categories[category]
        if within is not None and (limiter.queued or limiter.wait_time() > within):
            return False
        if self.wide is not None and not self.wide.can_try(reserve):
            return False
        await limiter.acquire(PLACE, waiting=waiting)
        if self.wide is None or self.wide.try_acquire(reserve):
            return True
        limiter.unrecord()
        return False

    def backoff(self, category: str, seconds: float) -> None:
        self.categories[category].backoff(seconds)
        if self.wide is not None:
            self.wide.backoff(seconds)
