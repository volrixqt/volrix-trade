from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

from core.marketdata import store
from core.marketdata.codec import decode_candles
from core.marketdata.ticks import rupees
from core.scheduling.market_calendar import IST

log = logging.getLogger("volrix.strategies")

PAPER_BROKER = "paper"
USD_SEGMENTS = ("DELTA_FO", "DELTA_INDEX")
DIGITS = {"INR": 2, "USD": 4}

Mark = tuple[float, int]
MINUTE_MS = 60_000
EXIT_KINDS = ("exit", "stop")


def today() -> date:
    return datetime.now(IST).date()


def _candle(payload: bytes | None):
    if not payload:
        return None
    try:
        return decode_candles(payload)[0]
    except Exception:
        return None


def usd_key(key: str | None) -> bool:
    return str(key or "").split(":")[0] in USD_SEGMENTS


def pick_mark(closed: list[bytes] | None, earlier: list[bytes] | None = None) -> Mark | None:
    candle = _candle(closed[0]) if closed else None
    if candle is None and earlier:
        candle = _candle(earlier[0])
    if candle is None:
        return None
    return rupees(candle.close), candle.minute


async def marks(redis, keys: Iterable[str], day: date | None = None) -> dict[str, Mark]:
    wanted = sorted({key for key in keys if key})
    if redis is None or not wanted:
        return {}
    day = day or today()
    pipe = redis.pipeline(transaction=False)
    for key in wanted:
        pipe.zrevrange(store.bar_key(day, key), 0, 0)
        if usd_key(key):
            pipe.zrevrange(store.bar_key(day - timedelta(days=1), key), 0, 0)
    try:
        results = iter(await pipe.execute())
    except Exception as exc:
        log.warning("Couldn't read marks from Redis (%s)", type(exc).__name__)
        return {}
    out: dict[str, Mark] = {}
    for key in wanted:
        closed = next(results)
        earlier = next(results) if usd_key(key) else None
        found = pick_mark(closed, earlier)
        if found is not None:
            out[key] = found
    return out


def merge_live(closed: dict[str, Mark], live: Any) -> tuple[dict[str, Mark], set[str]]:
    marks = dict(closed)
    fresh: set[str] = set()
    if not isinstance(live, dict):
        return marks, fresh
    for key, value in live.items():
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            continue
        price, at_ms = _number(value[0]), _number(value[1])
        if price is None or at_ms is None or price <= 0:
            continue
        current = marks.get(key)
        if current is None or at_ms > current[1] + MINUTE_MS:
            marks[key] = (price, int(at_ms))
            fresh.add(key)
    return marks, fresh


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def side_sign(side: Any) -> int:
    return -1 if str(side or "").lower() == "sell" else 1


def currency_of(snapshot: dict[str, Any]) -> str:
    value = str(snapshot.get("currency") or "").upper()
    if value in DIGITS:
        return value
    return "USD" if usd_key(snapshot.get("instrument")) else "INR"


def open_pnl(
    side: Any, entry: Any, mark: float | None, lots: Any, lot_size: Any, digits: int = 2
) -> float | None:
    held = _number(lots) or 0.0
    if held <= 0:
        return 0.0
    entry_price = _number(entry)
    if entry_price is None or mark is None:
        return None
    size = _number(lot_size) or 1.0
    return round(side_sign(side) * (mark - entry_price) * held * size, digits)


def account_booked(side: Any, account: dict[str, Any], lot_size: Any, digits: int = 2) -> float:
    exited = _number(account.get("exited")) or 0.0
    entry, exit_ = _number(account.get("entry_avg")), _number(account.get("exit_avg"))
    if exited <= 0 or entry is None or exit_ is None:
        return 0.0
    return round(side_sign(side) * (exit_ - entry) * exited * (_number(lot_size) or 1.0), digits)


def never_filled(snapshot: dict[str, Any], account: dict[str, Any]) -> bool:
    return (
        (_number(account.get("entered")) or 0.0) <= 0
        and (_number(account.get("exited")) or 0.0) <= 0
        and (bool(snapshot.get("final")) or account.get("status") in ("failed", "closed"))
    )


def fill_time(account: dict[str, Any], kinds: tuple[str, ...]) -> str | None:
    times = [
        order.get("updated_at") or order.get("sent_at")
        for order in account.get("orders") or []
        if isinstance(order, dict) and order.get("kind") in kinds and (_number(order.get("filled")) or 0) > 0
    ]
    times = [str(value) for value in times if value]
    return max(times, key=_instant) if times else None


def _instant(value: str) -> float:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def is_paper(broker: str | None) -> bool:
    return broker == PAPER_BROKER


def account_names(accounts: Iterable) -> dict[int, tuple[str, str | None]]:
    names: dict[int, tuple[str, str | None]] = {}
    for account in accounts:
        names[account.id] = (account.label, account.broker)
    return names


def _flag(rule: Any, name: str) -> bool:
    return isinstance(rule, dict) and bool(rule.get(name))


def reenter_blocked(snapshot: dict[str, Any], strategy_state: str | None) -> str | None:
    if snapshot.get("state") != "DONE":
        return "The leg is still open."
    if snapshot.get("archived"):
        return "The leg belongs to an earlier run of the strategy."
    if snapshot.get("ended"):
        return "The strategy has already ended this leg."
    if strategy_state != "running":
        return "The strategy isn't running."
    return None


def leg_out(
    snapshot: dict[str, Any],
    mark: Mark | None,
    names: dict[int, tuple[str, str | None]],
    strategy_state: str | None,
    live: bool = False,
) -> dict[str, Any]:
    price, at_ms = mark if mark is not None else (None, None)
    side, lot_size = snapshot.get("side"), snapshot.get("lot_size")
    currency = currency_of(snapshot)
    digits = DIGITS[currency]
    leg_open = open_pnl(side, snapshot.get("entry_price"), price, snapshot.get("open_lots"), lot_size, digits)
    booked = _number(snapshot.get("booked_pnl")) or 0.0
    accounts = []
    for account in snapshot.get("accounts") or []:
        if not isinstance(account, dict):
            continue
        try:
            account_id = int(account.get("account_id"))
        except (TypeError, ValueError):
            account_id = None
        label, broker = names.get(account_id, (f"Account {account_id}", None))
        entered = _number(account.get("entered")) or 0.0
        exited = _number(account.get("exited")) or 0.0
        held = entered - exited
        account_open = open_pnl(side, account.get("entry_avg"), price, held, lot_size, digits)
        booked_here = account_booked(side, account, lot_size, digits)
        accounts.append(
            {
                **account,
                "label": label,
                "broker": broker,
                "open_pnl": account_open,
                "fill_pnl": 0.0
                if never_filled(snapshot, account)
                else None
                if entered <= 0 or account_open is None
                else round(booked_here + account_open, digits),
                "entry_at": fill_time(account, ("entry",))
                or (snapshot.get("entry_at") if entered > 0 else None),
                "exit_at": fill_time(account, EXIT_KINDS)
                or (snapshot.get("exit_at") if exited > 0 and held <= 0 else None),
            }
        )
    filled = [account for account in accounts if (_number(account.get("entered")) or 0) > 0]
    fills_pnl = (
        0.0
        if accounts and not filled and all(never_filled(snapshot, account) for account in accounts)
        else None
        if not filled or any(account["fill_pnl"] is None for account in filled)
        else round(sum(account["fill_pnl"] for account in filled), digits)
    )
    blocked = reenter_blocked(snapshot, strategy_state)
    return {
        **snapshot,
        "currency": currency,
        "mark": price,
        "mark_at_ms": at_ms,
        "mark_live": bool(live and price is not None),
        "trail_on": _flag(snapshot.get("trail"), "isTrailSL"),
        "reentry_on": _flag(snapshot.get("reentry_sl"), "isReEntry")
        or _flag(snapshot.get("reentry_tg"), "isReEntry"),
        "open_pnl": leg_open,
        "pnl": None if leg_open is None else round(booked + leg_open, digits),
        "fill_pnl": fills_pnl,
        "accounts": accounts,
        "strategy_state": strategy_state,
        "can_reenter": blocked is None,
        "reenter_blocked": blocked,
    }


ROW_FIELDS = (
    "uid",
    "strategy_id",
    "strategy_name",
    "leg_id",
    "name",
    "display",
    "symbol",
    "instrument",
    "segment",
    "side",
    "lots",
    "lot_size",
    "qty",
    "open_lots",
    "state",
    "phase",
    "final",
    "attention",
    "no_price_since_ms",
    "mode",
    "currency",
    "cycle",
    "entry_price",
    "entry_at",
    "exit_price",
    "exit_at",
    "exit_reason",
    "sl_levels",
    "target_levels",
    "primary_sl",
    "hit_sl",
    "hit_target",
    "wait_trigger",
    "reentry_frozen",
    "can_reenter",
    "reenter_blocked",
    "strategy_state",
    "mark",
    "mark_at_ms",
    "mark_live",
    "trail_on",
    "reentry_on",
    "open_pnl",
    "pnl",
    "fill_pnl",
    "booked_pnl",
    "updated_at",
    "version",
)
ACCOUNT_ROW_FIELDS = (
    "account_id",
    "label",
    "broker",
    "multiplier",
    "lots",
    "status",
    "entered",
    "exited",
    "entry_avg",
    "exit_avg",
    "open_pnl",
    "pnl",
    "fill_pnl",
    "entry_at",
    "exit_at",
    "error",
    "stop_state",
    "broker_mismatch",
)


def leg_row(leg: dict[str, Any]) -> dict[str, Any]:
    row = {name: leg.get(name) for name in ROW_FIELDS}
    row["accounts"] = [
        {name: account.get(name) for name in ACCOUNT_ROW_FIELDS}
        for account in leg.get("accounts") or []
        if isinstance(account, dict)
    ]
    return row


def is_waiting(leg: dict[str, Any]) -> bool:
    return not leg.get("final") and leg.get("state") == "WT"


def is_open(leg: dict[str, Any]) -> bool:
    return not leg.get("final") and leg.get("state") != "WT"


def _accounts(leg: dict[str, Any]) -> list[dict[str, Any]]:
    return [account for account in leg.get("accounts") or [] if isinstance(account, dict)]


def leg_open(leg: dict[str, Any], digits: int = 2) -> float | None:
    if leg.get("final"):
        return 0.0
    accounts = _accounts(leg)
    if not accounts:
        return leg.get("open_pnl")
    values = [
        account.get("open_pnl")
        for account in accounts
        if (_number(account.get("entered")) or 0.0) - (_number(account.get("exited")) or 0.0) > 0
    ]
    if any(value is None for value in values):
        return None
    return round(sum(values), digits)


def leg_booked(leg: dict[str, Any], digits: int = 2) -> float:
    accounts = _accounts(leg)
    if not accounts:
        return _number(leg.get("booked_pnl")) or 0.0
    return round(
        sum(account_booked(leg.get("side"), account, leg.get("lot_size"), digits) for account in accounts),
        digits,
    )


def total_open(legs: list[dict[str, Any]], digits: int = 2) -> float | None:
    values = [leg_open(leg, digits) for leg in legs if not leg.get("final")]
    if any(value is None for value in values):
        return None
    return round(sum(values), digits)


def total_booked(legs: list[dict[str, Any]], digits: int = 2) -> float:
    return round(sum(leg_booked(leg, digits) for leg in legs), digits)


def summary(legs: list[dict[str, Any]]) -> dict[str, Any]:
    rupee = [leg for leg in legs if currency_of(leg) == "INR"]
    dollar = [leg for leg in legs if currency_of(leg) == "USD"]
    digits = DIGITS["USD"]
    return {
        "open": sum(1 for leg in legs if is_open(leg)),
        "waiting": sum(1 for leg in legs if is_waiting(leg)),
        "attention": sum(1 for leg in legs if leg.get("attention") and not leg.get("final")),
        "open_pnl": total_open(rupee),
        "booked_pnl": total_booked(rupee),
        "usd": {"open_pnl": total_open(dollar, digits), "booked_pnl": total_booked(dollar, digits)}
        if dollar
        else None,
    }
