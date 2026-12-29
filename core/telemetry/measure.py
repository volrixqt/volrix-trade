from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Callable
from typing import Any

import httpx

from brokers.shared.base import (
    BrokerError,
    BrokerNotReached,
    BrokerUnreachable,
    RateLimited,
    RouteError,
    SessionExpired,
    UnreadableAnswer,
)

from .counters import RECORDER, Recorder

METHODS = {
    "place": "place_order",
    "place_test_order": "place_order",
    "modify": "modify_order",
    "cancel": "cancel_order",
    "cancel_order": "cancel_order",
    "order_book": "order_book",
    "orders_by_id": "order_book",
    "trade_book": "order_book",
    "order_status": "order_book",
    "positions": "positions",
    "funds": "funds",
    "last_price": "quotes",
    "last_prices": "quotes",
    "candles": "history",
    "auto_login": "login",
    "complete_login": "login",
    "finish_code_login": "login",
    "renew_session": "login",
    "verify": "other",
    "leverage": "other",
    "set_leverage": "other",
}


def _transport(exc: BaseException | None) -> str | None:
    if isinstance(exc, httpx.ConnectTimeout):
        return "unreachable"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return "unreachable"
    return None


def category(exc: BaseException) -> str:
    if isinstance(exc, RateLimited):
        return "rate_limited"
    if isinstance(exc, SessionExpired):
        return "session_expired"
    if isinstance(exc, RouteError):
        return "unreachable"
    found = _transport(exc) or _transport(exc.__cause__) or _transport(exc.__context__)
    if found is not None:
        return found
    if isinstance(exc, UnreadableAnswer):
        return "other"
    if isinstance(exc, (BrokerUnreachable, BrokerNotReached)):
        return "unreachable"
    if isinstance(exc, BrokerError):
        return "rejected"
    if isinstance(exc, OSError):
        return "unreachable"
    return "other"


def refused(op: str, result: Any) -> bool:
    if op != "place_order":
        return False
    try:
        return bool(getattr(result, "rejected", None)) or getattr(result, "state", None) == "rejected"
    except Exception:
        return False


def timed(func: Callable[..., Any], broker: str, op: str, recorder: Recorder) -> Callable[..., Any]:
    @functools.wraps(func)
    async def call(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        try:
            result = await func(*args, **kwargs)
        except Exception as exc:
            try:
                recorder.call(broker, op, time.perf_counter() - start, category(exc))
            except Exception:
                pass
            raise
        try:
            recorder.call(
                broker, op, time.perf_counter() - start, "rejected" if refused(op, result) else None
            )
        except Exception:
            pass
        return result

    return call


class Measured:
    __slots__ = ("_target", "_broker", "_recorder", "_wrapped")

    def __init__(self, target: Any, broker: str, recorder: Recorder | None = None) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_broker", broker)
        object.__setattr__(self, "_recorder", recorder or RECORDER)
        object.__setattr__(self, "_wrapped", {})

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        op = METHODS.get(name)
        if op is None or not inspect.iscoroutinefunction(value):
            return value
        cached = self._wrapped.get(name)
        if cached is not None and cached.__wrapped__ == value:
            return cached
        wrapped = timed(value, self._broker, op, self._recorder)
        self._wrapped[name] = wrapped
        return wrapped

    def __setattr__(self, name: str, value: Any) -> None:
        self._wrapped.pop(name, None)
        setattr(self._target, name, value)

    def __repr__(self) -> str:
        return f"Measured({self._target!r})"


def measured(target: Any, broker: str, recorder: Recorder | None = None) -> Any:
    if target is None or isinstance(target, Measured):
        return target
    return Measured(target, broker, recorder)


def unwrap(target: Any) -> Any:
    return object.__getattribute__(target, "_target") if isinstance(target, Measured) else target
