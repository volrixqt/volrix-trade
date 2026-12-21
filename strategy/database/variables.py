from __future__ import annotations

import hashlib
import io
import pickle
import sys
import types
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from core.marketdata.store import redis_url as default_redis_url
from core.scheduling.market_calendar import IST
from core.strategies import saved_values
from core.strategies.variables import continue_key as _continue_key
from core.strategies.variables import variables_key
from strategy.database.connection import connect_redis

CONTINUING = "1"
ENDED = "0"
KEEP_SECONDS = 30 * 24 * 3600
CARRIED = ("trades", "_fixData", "_triggers")
USER_STATE = ("actions_all",)
LEG_TAG = "volrix-leg"
UNSHARED = frozenset(
    {
        type(None),
        bool,
        int,
        float,
        complex,
        str,
        bytes,
        tuple,
        frozenset,
        date,
        datetime,
        time,
        timedelta,
        Decimal,
        type,
        types.FunctionType,
        types.BuiltinFunctionType,
    }
)


@dataclass(frozen=True)
class LegRef:
    leg_id: str


class _LegPickler(pickle.Pickler):
    def __init__(self, file, leg_type, objects=None):
        super().__init__(file)
        self.leg_type = leg_type
        self.objects = objects

    def persistent_id(self, obj):
        if self.leg_type is not None and isinstance(obj, self.leg_type):
            leg_id = getattr(obj, "legID", None)
            if leg_id is not None:
                return (LEG_TAG, str(leg_id))
        if self.objects is not None and type(obj) not in UNSHARED:
            self.objects.append(obj)
        return None


def _saved_getattr(owner: Any, name: Any) -> Any:
    import zoneinfo

    if owner is zoneinfo.ZoneInfo and name == "_unpickle":
        return zoneinfo.ZoneInfo._unpickle
    raise pickle.UnpicklingError("A saved variable asks for an attribute that can't be restored")


class _LegUnpickler(pickle.Unpickler):
    def persistent_load(self, pid):
        if isinstance(pid, tuple) and len(pid) == 2 and pid[0] == LEG_TAG:
            return LegRef(pid[1])
        raise pickle.UnpicklingError("Unknown saved reference")

    def find_class(self, module, name):
        if (module, name) == ("builtins", "getattr") and type(module) is str and type(name) is str:
            return _saved_getattr
        if saved_values.allowed(module, name):
            return super().find_class(module, name)
        if saved_values.own_global(module, name):
            value = getattr(sys.modules.get(module), "__dict__", {}).get(name)
            if isinstance(value, type | types.FunctionType) and getattr(value, "__module__", None) == module:
                return super().find_class(module, name)
        raise pickle.UnpicklingError(f"{module}.{name} can't be restored into a strategy")


def dumps(value: Any, leg_type: type | None = None, objects: list[Any] | None = None) -> bytes:
    buffer = io.BytesIO()
    _LegPickler(buffer, leg_type, objects).dump(value)
    return buffer.getvalue()


def shared_references(graph: dict[Any, list[Any]]) -> tuple:
    homes: dict[int, tuple[Any, int]] = {}
    links = []
    for name, objects in graph.items():
        for position, item in enumerate(objects):
            home = homes.setdefault(id(item), (name, position))
            if home[0] != name:
                links.append((name, position, *home))
    return tuple(links)


def loads(raw: bytes) -> Any:
    return _LegUnpickler(io.BytesIO(raw)).load()


def restorable(blob: bytes) -> bool:
    try:
        loads(blob)
    except Exception:
        return False
    return True


def resolve_legs(value: Any, legs: dict, memo: dict[int, tuple[Any, Any]] | None = None) -> Any:
    memo = {} if memo is None else memo
    if isinstance(value, LegRef):
        return legs.get(value.leg_id)
    if isinstance(value, tuple):
        return tuple(resolve_legs(item, legs, memo) for item in value if not _missing(item, legs))
    if not isinstance(value, list | set | dict):
        return value
    known = memo.get(id(value))
    if known is not None:
        return known[1]
    out: Any = [] if isinstance(value, list) else set() if isinstance(value, set) else {}
    memo[id(value)] = (value, out)
    if isinstance(value, list):
        out.extend(resolve_legs(item, legs, memo) for item in value if not _missing(item, legs))
    elif isinstance(value, set):
        out.update(resolve_legs(item, legs, memo) for item in value if not _missing(item, legs))
    else:
        for name, item in value.items():
            out[name] = resolve_legs(item, legs, memo)
    return out


def restore_values(strategy: Any, values: dict[str, Any], carried: dict[str, Any], legs: dict) -> None:
    memo: dict[int, tuple[Any, Any]] = {}
    strategy.__dict__.update({name: resolve_legs(value, legs, memo) for name, value in values.items()})
    apply_carried(strategy, {name: resolve_legs(value, legs, memo) for name, value in carried.items()})


def _missing(item: Any, legs: dict) -> bool:
    return isinstance(item, LegRef) and item.leg_id not in legs


def _private_sdk_names() -> frozenset[str]:
    try:
        from core.strategies.code_rules import sdk_private_names

        return sdk_private_names()
    except Exception:
        return frozenset()


def key(strategy_id: str) -> str:
    return variables_key(strategy_id)


def continue_key(strategy_id: str) -> str:
    return _continue_key(strategy_id)


def _text(raw: Any) -> str | None:
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


@dataclass
class Saved:
    day: date | None
    values: dict[str, Any]
    continue_vars: bool = False
    continued_from: date | None = None
    carried: dict[str, Any] = field(default_factory=dict)
    owner: str = ""


@dataclass
class Variables:
    redis: Any
    strategy_id: str
    owner: str = ""
    created: date | None = None
    base: frozenset[str] = field(default_factory=frozenset)
    last: bytes | None = None
    skipped: set[str] = field(default_factory=set)
    leg_type: type | None = None
    private: frozenset[str] = field(default_factory=_private_sdk_names)
    checked: dict[Any, tuple[int, int]] = field(default_factory=dict)
    signature: tuple | None = None

    def remember_base(self, strategy: Any, sdk_class: type | None = None) -> None:
        names = set(vars(strategy))
        if sdk_class is not None:
            names.update(dir(sdk_class))
        self.base = frozenset(names)

    def own(self, strategy: Any) -> tuple[dict[str, Any], list[str]]:
        values, failed, _ = self.own_marked(strategy)
        return values, failed

    def own_marked(
        self, strategy: Any, graph: dict[Any, list[Any]] | None = None
    ) -> tuple[dict[str, Any], list[str], list[tuple[str, tuple[int, int]]]]:
        values, failed, marks = {}, [], []
        for name, value in vars(strategy).items():
            if name in USER_STATE:
                pass
            elif name in self.base or name in CARRIED or name in self.private or name.startswith("__"):
                continue
            mark = self.mark(name, value, graph)
            if mark is None:
                failed.append(name)
                continue
            values[name] = value
            marks.append((name, mark))
        return values, failed, marks

    def mark(
        self, name: Any, value: Any, graph: dict[Any, list[Any]] | None = None
    ) -> tuple[int, int] | None:
        objects: list[Any] | None = None if graph is None else []
        try:
            blob = dumps(value, self.leg_type, objects)
        except Exception:
            return None
        mark = (len(blob), hash(blob))
        if self.checked.get(name) != mark:
            if not restorable(blob):
                self.checked.pop(name, None)
                return None
            self.checked[name] = mark
        if graph is not None:
            graph[name] = objects or []
        return mark

    def storable(self, name: str, value: Any) -> bool:
        return self.mark(name, value) is not None

    def carried(
        self, strategy: Any, graph: dict[Any, list[Any]] | None = None
    ) -> tuple[dict[str, Any], list[tuple[str, tuple[int, int]]]]:
        out, marks = {}, []
        for name, value in carried_values(strategy):
            mark = self.mark(("carried", name), value, graph)
            if mark is not None:
                out[name] = value
                marks.append((name, mark))
        return out, marks

    def save(self, strategy: Any, day: date | None) -> list[str]:
        if self.redis is None:
            return []
        graph: dict[Any, list[Any]] = {}
        values, failed, marks = self.own_marked(strategy, graph)
        continuing = bool(getattr(strategy, "_continueVars", False))
        continued_from = getattr(strategy, "_continuedFrom", None)
        carried, carried_marks = self.carried(strategy, graph)
        new = [name for name in failed if name not in self.skipped]
        self.skipped.update(failed)
        signature = (
            day,
            tuple(marks),
            continuing,
            continued_from,
            tuple(carried_marks),
            self.owner,
            shared_references(graph),
        )
        if self.last is not None and signature == self.signature:
            return new
        blob = dumps(
            {
                "day": day,
                "values": values,
                "continue_vars": continuing,
                "continued_from": continued_from,
                "carried": carried,
                "owner": self.owner,
            },
            self.leg_type,
        )
        digest = hashlib.sha256(blob).digest()
        if digest != self.last:
            self.redis.set(key(self.strategy_id), blob, ex=KEEP_SECONDS)
            self.redis.set(continue_key(self.strategy_id), CONTINUING if continuing else ENDED, ex=KEEP_SECONDS)
            self.last = digest
        self.signature = signature
        return new

    def load(self) -> Saved | None:
        if self.redis is None:
            return None
        raw = self.redis.get(key(self.strategy_id))
        if not raw:
            return None
        try:
            data = loads(raw)
        except Exception:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("values"), dict):
            return None
        carried = data.get("carried")
        ended = _text(self.redis.get(continue_key(self.strategy_id))) == ENDED
        return Saved(
            data.get("day"),
            data["values"],
            bool(data.get("continue_vars")) and not ended,
            data.get("continued_from"),
            carried if isinstance(carried, dict) else {},
            str(data.get("owner") or ""),
        )

    def foreign(self, saved: Saved) -> str | None:
        if not self.owner:
            return None
        if saved.owner:
            return None if saved.owner == self.owner else "they belong to an earlier strategy that had this id"
        if self.created is not None and (saved.day is None or saved.day < self.created):
            return (
                f"they were saved on {saved.day or 'an unknown day'}, before this strategy was created "
                f"on {self.created}"
            )
        return None

    def touch(self) -> None:
        if self.redis is not None:
            self.redis.expire(key(self.strategy_id), KEEP_SECONDS)

    def clear(self) -> None:
        if self.redis is not None:
            self.redis.delete(key(self.strategy_id))
            self.redis.delete(continue_key(self.strategy_id))
        self.last = None
        self.signature = None


def end_continuation(redis: Any, strategy_id: str) -> bool:
    if redis is None or not redis.exists(key(strategy_id)):
        return False
    was = _text(redis.get(continue_key(strategy_id)))
    redis.set(continue_key(strategy_id), ENDED, ex=KEEP_SECONDS)
    return was == CONTINUING


def carried_values(strategy: Any) -> list[tuple[str, Any]]:
    out = []
    for name in CARRIED:
        value = strategy.__dict__.get(name)
        if value is None:
            continue
        if name == "_triggers":
            value = [item for item in value if isinstance(item, str)]
        out.append((name, value))
    return out


def carried_state(strategy: Any, leg_type: type | None = None) -> dict[str, Any]:
    out = {}
    for name, value in carried_values(strategy):
        try:
            blob = dumps(value, leg_type)
        except Exception:
            continue
        if restorable(blob):
            out[name] = value
    return out


def _trade_key(trade: Any) -> Any:
    if isinstance(trade, dict):
        return (trade.get("_uid"), trade.get("exitTime"), trade.get("lots"))
    return id(trade)


def apply_carried(strategy: Any, carried: dict[str, Any]) -> None:
    if "_fixData" in carried:
        strategy._fixData = carried["_fixData"]
    if "_triggers" in carried:
        current = list(strategy.__dict__.get("_triggers") or [])
        strategy._triggers = [item for item in carried["_triggers"] if item not in current] + current
    if "trades" in carried:
        saved = list(carried["trades"])
        seen = {_trade_key(trade) for trade in saved}
        strategy.trades = saved + [
            trade for trade in strategy.__dict__.get("trades") or [] if _trade_key(trade) not in seen
        ]
        strategy.intradayTrades = [
            trade for trade in strategy.__dict__.get("intradayTrades") or [] if _trade_key(trade) not in seen
        ]


def created_day(value: Any) -> date | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(IST).date()


def should_restore(saved: Saved, today: date, intraday: bool, carries_over: bool) -> bool:
    if saved.day == today:
        return True
    return not intraday and (carries_over or saved.continue_vars)


def continuation_ender() -> Callable[[str], bool] | None:
    redis = connect_redis(default_redis_url())
    if redis is None:
        return None
    return lambda strategy_id: end_continuation(redis, strategy_id)
