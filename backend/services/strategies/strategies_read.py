from __future__ import annotations

import io
import itertools
import json
import logging
import math
import pickle
import time
import zoneinfo
from collections import Counter, OrderedDict, defaultdict, deque
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from decimal import Decimal
from fractions import Fraction
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from core.messaging.messaging import LEGS_PRICES
from core.strategies import saved_values

from ...database import strategies as queries
from ...database.session import Db, utcnow
from ...models import BrokerAccount, Leg, Strategy, StrategyAccount
from ...nats.strategies import _ask
from ...schemas.strategies import (
    CheckOut,
    LegCounts,
    PnlOut,
    StrategyAccountOut,
    StrategyDetail,
    StrategyOut,
)
from ..accounts.accounts_sessions import session_active
from . import pnl
from .code_check import check
from .spec import (
    PAPER_BROKER,
    kind_mode,
    levels_check_of,
    normal_execution,
    strategy_currency,
    strategy_kind,
    with_levels_check,
)
from .strategy_schedule import next_sessions

log = logging.getLogger("volrix.strategies")

ACTIVE_STATES = ("starting", "running", "waiting", "stopping")
PRICES_TIMEOUT = 0.25
PRICES_RETRY_SECONDS = 5.0


def is_running(strategy: Strategy) -> bool:
    return strategy.desired_state == "running" or strategy.state in ACTIVE_STATES


async def _strategy(db: AsyncSession, strategy_id: int) -> Strategy:
    strategy = await queries.strategy_by_id(db, strategy_id)
    if strategy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This strategy doesn't exist.")
    return strategy


async def _links(db: AsyncSession, strategy_ids: list[int]) -> dict[int, list[StrategyAccount]]:
    out: dict[int, list[StrategyAccount]] = {sid: [] for sid in strategy_ids}
    if strategy_ids:
        rows = await queries.links_of(db, strategy_ids)
        for row in rows:
            out.setdefault(row.strategy_id, []).append(row)
    return out


async def _broker_accounts(db: AsyncSession) -> dict[int, BrokerAccount]:
    return {account.id: account for account in await queries.broker_accounts(db)}


def brokers_of(accounts: dict[int, BrokerAccount]) -> dict[int, str]:
    return {account_id: account.broker for account_id, account in accounts.items()}


async def paper_account_id(db: AsyncSession) -> int | None:
    return await queries.first_account_id_of_broker(db, PAPER_BROKER)


def _redis(request: Request):
    return getattr(request.app.state, "redis", None)


async def strategy_outs(
    request: Request, db: AsyncSession, strategies: list[Strategy], with_code: bool = False
) -> list[StrategyOut]:
    ids = [s.id for s in strategies]
    links = await _links(db, ids)
    accounts = await _broker_accounts(db)
    legs: list[Leg] = []
    if ids:
        legs = list(await queries.legs_open_or_of_day(db, [str(i) for i in ids], pnl.today()))
    try:
        sessions = await next_sessions(db, strategies)
    except Exception:
        log.warning("Couldn't work out the strategies' next sessions", exc_info=True)
        sessions = {}
    await db.commit()
    marks, live = await leg_marks(request, [leg.snapshot for leg in legs if not leg.final])
    names = pnl.account_names(accounts.values())
    by_strategy: dict[str, list[dict[str, Any]]] = {}
    for leg in legs:
        by_strategy.setdefault(leg.strategy_id, []).append(
            pnl.leg_out(leg.snapshot, marks.get(leg.instrument), names, None, leg.instrument in live)
        )
    now = utcnow()
    brokers = brokers_of(accounts)
    out = []
    for strategy in strategies:
        result = check(strategy.code, strategy.class_name)
        rows = by_strategy.get(str(strategy.id), [])
        summary = pnl.summary(rows)
        open_value = summary["open_pnl"]
        usd = summary["usd"]
        kind = strategy_kind(links.get(strategy.id, []), brokers)
        params, execution = with_levels_check(
            strategy.params or {},
            normal_execution(strategy.execution),
            levels_check_of(strategy.params, strategy.execution),
        )
        values = {
            "id": strategy.id,
            "name": strategy.name,
            "description": strategy.description or "",
            "class_name": strategy.class_name,
            "params": params,
            "execution": {**execution, "mode": kind_mode(kind)},
            "kind": kind,
            "state": strategy.state,
            "state_message": strategy.state_message,
            "desired_state": strategy.desired_state,
            "autorun": strategy.autorun is not False,
            "next_session": sessions.get(strategy.id),
            "run_id": strategy.run_id,
            "last_candle": strategy.last_candle,
            "started_at": strategy.started_at,
            "stopped_at": strategy.stopped_at,
            "created_at": strategy.created_at,
            "updated_at": strategy.updated_at,
            "accounts": [
                StrategyAccountOut(
                    account_id=link.account_id,
                    label=accounts[link.account_id].label if link.account_id in accounts else "",
                    broker=accounts[link.account_id].broker if link.account_id in accounts else "",
                    multiplier=link.multiplier,
                    leverage=link.leverage,
                    enabled=link.enabled,
                    connected=link.account_id in accounts and session_active(accounts[link.account_id], now),
                )
                for link in links.get(strategy.id, [])
            ],
            "check": CheckOut(
                ok=result.ok, class_name=result.class_name, errors=result.errors, warnings=result.warnings
            ),
            "legs": LegCounts(
                open=summary["open"], waiting=summary["waiting"], attention=summary["attention"]
            ),
            "pnl": PnlOut(
                open=open_value,
                booked=summary["booked_pnl"],
                total=None if open_value is None else round(open_value + summary["booked_pnl"], 2),
            ),
            "currency": strategy_currency(strategy.params),
            "entries_paused": bool(strategy.entries_paused),
            "pnl_usd": None
            if usd is None
            else PnlOut(
                open=usd["open_pnl"],
                booked=usd["booked_pnl"],
                total=None
                if usd["open_pnl"] is None
                else round(usd["open_pnl"] + usd["booked_pnl"], pnl.DIGITS["USD"]),
            ),
        }
        out.append(StrategyDetail(**values, code=strategy.code) if with_code else StrategyOut(**values))
    return out


async def strategy_detail(request: Request, db: AsyncSession, strategy: Strategy) -> StrategyDetail:
    return (await strategy_outs(request, db, [strategy], with_code=True))[0]


async def strategy_out(request: Request, db: AsyncSession, strategy: Strategy) -> StrategyOut:
    return (await strategy_outs(request, db, [strategy]))[0]


async def live_prices(request: Request, keys: list[str]) -> dict[str, Any]:
    if not keys:
        return {}
    state = request.app.state
    if time.monotonic() < getattr(state, "legs_prices_retry_at", 0.0):
        return {}
    reply = await _ask(request, LEGS_PRICES, {"keys": keys}, PRICES_TIMEOUT)
    if reply is None or not reply.get("ok"):
        state.legs_prices_retry_at = time.monotonic() + PRICES_RETRY_SECONDS
        return {}
    prices = reply.get("prices")
    return prices if isinstance(prices, dict) else {}


async def leg_marks(
    request: Request, snapshots: list[dict[str, Any]]
) -> tuple[dict[str, pnl.Mark], set[str]]:
    keys = {str(s.get("instrument") or "") for s in snapshots}
    closed = await pnl.marks(_redis(request), keys)
    open_keys = sorted({str(s.get("instrument") or "") for s in snapshots if not s.get("final")} - {""})
    return pnl.merge_live(closed, await live_prices(request, open_keys))


STATE_BUILTINS = tuple(name for name in saved_values.BUILTINS if name not in ("range", "bytearray", "str"))
STATE_STDLIB = frozenset(
    (module, name)
    for module, names in (
        ("builtins", STATE_BUILTINS),
        ("datetime", ("date", "datetime", "time", "timedelta", "timezone")),
        ("zoneinfo", ("ZoneInfo",)),
        ("decimal", ("Decimal",)),
        ("fractions", ("Fraction",)),
        ("collections", ("OrderedDict", "defaultdict", "deque", "Counter")),
    )
    for name in names
)
STATE_MAX_DEPTH = 4
STATE_MAX_ITEMS = 50
STATE_MAX_STR = 300
STATE_MAX_KEY = 100
STATE_MAX_NODES = 2000
STATE_MAX_INT_BITS = 256
STATE_CODECS = frozenset({"latin1", "latin-1", "utf-8", "utf8", "ascii"})


class _LegSummary:
    def __init__(self, leg_id: str):
        self.leg_id = leg_id


class _Opaque:
    def __init__(self, label: str):
        self.label = label

    def __call__(self, *args: Any, **kwargs: Any) -> _Opaque:
        return self

    def __setstate__(self, state: Any) -> None:
        return None


def _opaque_type(module: str, name: str) -> Any:
    label = f"<{module}.{name}>"

    class _Placeholder(_Opaque):
        def __new__(cls, *args: Any, **kwargs: Any) -> _Opaque:
            return _Opaque(label)

    return _Placeholder


def _safe_getattr(owner: Any, name: Any) -> Any:
    if owner is zoneinfo.ZoneInfo and name == "_unpickle":
        return zoneinfo.ZoneInfo._unpickle
    return _Opaque(f"<getattr:{name}>")


def _safe_bytearray(*args: Any) -> bytearray:
    if not args:
        return bytearray()
    if len(args) == 1 and isinstance(args[0], bytes | bytearray):
        return bytearray(args[0])
    raise ValueError("Unsupported bytearray constructor in state pickle.")


def _safe_str(*args: Any) -> str:
    if not args:
        return ""
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    raise ValueError("Unsupported str constructor in state pickle.")


def _safe_codecs_encode(value: Any, encoding: str = "utf-8", errors: str = "strict") -> bytes:
    if not isinstance(value, str) or not isinstance(encoding, str) or encoding.lower() not in STATE_CODECS:
        raise ValueError("Unsupported codecs.encode in state pickle.")
    return value.encode(encoding, errors)


class _SafeStateUnpickler(pickle.Unpickler):
    def persistent_load(self, pid: Any) -> Any:
        if isinstance(pid, tuple) and len(pid) == 2 and pid[0] == "volrix-leg":
            return _LegSummary(str(pid[1]))
        return _Opaque("<ref>")

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) == ("builtins", "getattr"):
            return _safe_getattr
        if (module, name) == ("builtins", "bytearray"):
            return _safe_bytearray
        if (module, name) == ("builtins", "str"):
            return _safe_str
        if (module, name) == ("_codecs", "encode"):
            return _safe_codecs_encode
        if (module, name) in STATE_STDLIB:
            return super().find_class(module, name)
        return _opaque_type(module, name)


def _decode_state(raw: bytes | str) -> Any:
    raw_bytes = raw if isinstance(raw, bytes) else raw.encode("utf-8")
    try:
        return _SafeStateUnpickler(io.BytesIO(raw_bytes)).load()
    except Exception:
        return json.loads(raw_bytes.decode("utf-8"))


def _state_int(value: int) -> int | str:
    bits = value.bit_length()
    return f"<int {bits} bits>" if bits > STATE_MAX_INT_BITS else value


def _state_key(key: Any) -> str:
    if isinstance(key, bool):
        return str(key)
    if isinstance(key, str):
        return key[:STATE_MAX_KEY]
    if isinstance(key, int):
        rendered = _state_int(key)
        return rendered if isinstance(rendered, str) else str(rendered)
    if isinstance(key, float):
        return str(key)
    return f"<{type(key).__name__}>"


def _summarize_state(value: Any, depth: int = 0, budget: list[int] | None = None) -> Any:
    if budget is None:
        budget = [STATE_MAX_NODES]
    if budget[0] <= 0:
        return "<truncated>"
    budget[0] -= 1
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _state_int(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return value if len(value) <= STATE_MAX_STR else value[: STATE_MAX_STR - 1] + "…"
    if isinstance(value, bytes | bytearray):
        return f"<bytes len={len(value)}>"
    if isinstance(value, datetime | date | dt_time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, Decimal):
        if len(value.as_tuple().digits) > STATE_MAX_STR:
            return "<Decimal>"
        rendered = str(value)
        return rendered if len(rendered) <= STATE_MAX_STR else rendered[: STATE_MAX_STR - 1] + "…"
    if isinstance(value, Fraction):
        if value.numerator.bit_length() > STATE_MAX_INT_BITS or value.denominator.bit_length() > STATE_MAX_INT_BITS:
            return "<Fraction>"
        return str(value)
    if isinstance(value, _LegSummary):
        return {"$leg": value.leg_id}
    if isinstance(value, _Opaque):
        return value.label
    if isinstance(value, dict | OrderedDict | defaultdict | Counter):
        if depth >= STATE_MAX_DEPTH:
            return f"<dict len={len(value)}>"
        out: dict[str, Any] = {}
        for index, (k, v) in enumerate(value.items()):
            if index >= STATE_MAX_ITEMS:
                out["__truncated__"] = len(value) - STATE_MAX_ITEMS
                break
            if budget[0] <= 0:
                out["__truncated__"] = "<truncated>"
                break
            out[_state_key(k)] = _summarize_state(v, depth + 1, budget)
        return out
    if isinstance(value, list | tuple | set | frozenset | deque):
        if depth >= STATE_MAX_DEPTH:
            return f"<{type(value).__name__} len={len(value)}>"
        shown: list[Any] = []
        for item in itertools.islice(value, STATE_MAX_ITEMS):
            if budget[0] <= 0:
                shown.append("<truncated>")
                return shown
            shown.append(_summarize_state(item, depth + 1, budget))
        if len(value) > STATE_MAX_ITEMS:
            shown.append(f"… (+{len(value) - STATE_MAX_ITEMS} more)")
        return shown
    return f"<{type(value).__name__}>"


def _iso_day(value: Any) -> str | None:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, str) and value:
        return value
    return None


def _flag_text(raw: bytes | str | None) -> str | None:
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)


def _extract_state(strategy_id: int, raw_vars: bytes | str, flag: str | None) -> dict[str, Any]:
    raw_len = len(raw_vars) if isinstance(raw_vars, bytes) else len(raw_vars.encode("utf-8"))
    try:
        decoded = _decode_state(raw_vars)
    except Exception:
        return {
            "strategy_id": strategy_id,
            "has_state": True,
            "day": None,
            "continue_vars": False,
            "continued_from": None,
            "continuation_flag": flag,
            "variables_count": 0,
            "variables": {},
            "carried_keys": [],
            "bytes": raw_len,
            "redis_available": True,
            "decode_error": True,
        }
    values = decoded.get("values") if isinstance(decoded, dict) and isinstance(decoded.get("values"), dict) else {}
    carried = decoded.get("carried") if isinstance(decoded, dict) and isinstance(decoded.get("carried"), dict) else {}
    ended = flag == "0"
    continue_vars = bool(decoded.get("continue_vars")) and not ended if isinstance(decoded, dict) else False
    return {
        "strategy_id": strategy_id,
        "has_state": True,
        "day": _iso_day(decoded.get("day")) if isinstance(decoded, dict) else None,
        "continue_vars": continue_vars,
        "continued_from": _iso_day(decoded.get("continued_from")) if isinstance(decoded, dict) else None,
        "continuation_flag": flag,
        "variables_count": len(values),
        "variables": _summarize_state(values),
        "carried_keys": sorted(_state_key(k) for k in itertools.islice(carried, STATE_MAX_NODES)),
        "bytes": raw_len,
        "redis_available": True,
    }


async def read_strategy_state(strategy_id: int, request: Request, db: Db) -> dict[str, Any]:
    strategy = await _strategy(db, strategy_id)
    await db.commit()
    redis = _redis(request)
    if redis is None:
        return {
            "strategy_id": strategy.id,
            "has_state": False,
            "day": None,
            "continue_vars": False,
            "continued_from": None,
            "continuation_flag": None,
            "variables_count": 0,
            "variables": {},
            "carried_keys": [],
            "bytes": 0,
            "redis_available": False,
        }
    try:
        raw_vars, raw_flag = await queries.saved_strategy_state(redis, strategy.id)
    except Exception:
        log.warning("Couldn't read strategy %s's saved state from Redis", strategy.id, exc_info=True)
        return {
            "strategy_id": strategy.id,
            "has_state": False,
            "day": None,
            "continue_vars": False,
            "continued_from": None,
            "continuation_flag": None,
            "variables_count": 0,
            "variables": {},
            "carried_keys": [],
            "bytes": 0,
            "redis_available": False,
        }
    flag = _flag_text(raw_flag)
    if not raw_vars:
        return {
            "strategy_id": strategy.id,
            "has_state": False,
            "day": None,
            "continue_vars": False,
            "continued_from": None,
            "continuation_flag": flag,
            "variables_count": 0,
            "variables": {},
            "carried_keys": [],
            "bytes": 0,
            "redis_available": True,
        }
    return await run_in_threadpool(_extract_state, strategy.id, raw_vars, flag)
