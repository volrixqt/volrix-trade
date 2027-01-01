from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.delta.rupees import usd_inr
from core.scheduling.market_calendar import IST

from ...database import pnl as queries
from ...database.session import Db
from ...database.updates import load_setting
from ...models import BrokerAccount, StrategyPnl, StrategyRun
from ..accounts.delta_currency import FUNDS_KEY
from ..history import history
from ..strategies import pnl
from . import series

Scope = Literal["all", "account", "strategy", "strategy_account"]
Mode = Literal["live", "paper"]
CountFrom = Literal["today", "entry"]
MAX_DAYS = 3660
CARRY_DAYS = 7
PRICE_LIMIT = 100_000
RECENT_DAYS = 5


def _when(value: str | None, name: str) -> date | datetime | None:
    if value is None or value == "":
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{name} must be a date (YYYY-MM-DD) or a timestamp.",
        ) from exc
    return moment.replace(tzinfo=IST) if moment.tzinfo is None else moment.astimezone(UTC)


def _day(value: date | datetime) -> date:
    return value.astimezone(IST).date() if isinstance(value, datetime) else value


def _mode_of(broker: str | None) -> Mode:
    return "paper" if pnl.is_paper(broker) else "live"


PAPER_IDS = select(BrokerAccount.id).where(BrokerAccount.broker == pnl.PAPER_BROKER)


async def usd_rate(db: AsyncSession, currency: str) -> float | None:
    if currency != "INR":
        return None
    stored = (await load_setting(db, FUNDS_KEY)).get("delta_currency")
    return None if stored == "USD" else float(usd_inr())


def _filters(
    scope: Scope,
    mode: Mode,
    currency: str,
    strategy_id: int | None,
    account_id: int | None,
    rate: float | None = None,
) -> list[Any]:
    where: list[Any] = [
        StrategyPnl.currency.in_((currency, "USD")) if rate is not None else StrategyPnl.currency == currency
    ]
    if scope in ("account", "strategy_account"):
        where.append(StrategyPnl.account_id == account_id)
    elif mode == "paper":
        where.append(StrategyPnl.account_id.in_(PAPER_IDS))
    else:
        where.append(StrategyPnl.account_id.not_in(PAPER_IDS))
    if scope in ("strategy", "strategy_account"):
        where.append(StrategyPnl.strategy_id == strategy_id)
    return where


def _scaled(value: float | None, factor: float) -> float | None:
    return value * factor if value is not None and factor != 1.0 else value


def _row(found: tuple, rate: float | None) -> series.Row:
    strategy, account, day, minute, booked, opened, total, legs, currency, *of_day = found
    factor = rate if rate is not None and currency == "USD" else 1.0
    return series.Row(
        (strategy, account),
        day,
        minute,
        booked * factor,
        _scaled(opened, factor),
        _scaled(total, factor),
        legs,
        *(_scaled(value, factor) for value in of_day),
    )


async def _rows(
    db: AsyncSession, where: list[Any], first: date, last: date, rate: float | None = None
) -> list[series.Row]:
    result = await queries.minute_rows(db, where, first, last)
    return [_row(found, rate) for found in result.all()]


async def _day_ends(
    db: AsyncSession, where: list[Any], lower: date, upper: date, rate: float | None = None
) -> list[series.Row]:
    result = await queries.day_end_rows(db, where, lower, upper)
    return [_row(found, rate) for found in result.all()]


async def _carry(db: AsyncSession, where: list[Any], first: date, rate: float | None = None) -> series.Carry:
    earliest = await queries.earliest_day_before(db, where, first)
    if earliest is None:
        return {}
    rows: list[series.Row] = []
    upper, span = first, CARRY_DAYS
    while True:
        lower = max(earliest, upper - timedelta(days=span))
        rows = await _day_ends(db, where, lower, upper, rate) + rows
        if lower <= earliest or series.settled(rows):
            return series.carried(rows)
        upper, span = lower, span * 4


async def _recent_days(db: AsyncSession, where: list[Any], last: date, count: int) -> list[date]:
    found = await queries.recent_days(db, where, last, count)
    return list(found)


async def _shared_days(db: AsyncSession, last: date, count: int) -> list[date]:
    found = await queries.days_before(db, last, count - 1)
    return [last, *found]


async def _names(db: AsyncSession) -> tuple[dict[int, tuple[str, str | None]], dict[int, str]]:
    accounts = pnl.account_names(await queries.accounts(db))
    strategies = dict(await queries.strategy_names(db))
    return accounts, strategies


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _out(items: list[dict]) -> list[dict]:
    return [{name: _iso(value) for name, value in item.items()} for item in items]


async def _run(db: AsyncSession, strategy_id: int, run_id: str) -> StrategyRun:
    run = await queries.run_by_id(db, run_id)
    if run is None or run.strategy_id != strategy_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That run doesn't exist for this strategy.")
    return run


def _run_label(run: StrategyRun) -> str:
    def when(value: datetime) -> str:
        local = value.astimezone(IST)
        return f"{local.day} {local:%b %H:%M}"

    start = run.started_at.astimezone(IST)
    if run.ended_at is None:
        return f"Run {when(run.started_at)} → now"
    end = run.ended_at.astimezone(IST)
    return (
        f"Run {when(run.started_at)} → {f'{end:%H:%M}' if end.date() == start.date() else when(run.ended_at)}"
    )


def _label(
    scope: Scope,
    mode: Mode,
    strategy_id: int | None,
    account_id: int | None,
    accounts: dict[int, tuple[str, str | None]],
    strategies: dict[int, str],
) -> str:
    strategy = strategies.get(strategy_id or 0, f"Strategy {strategy_id}")
    account = accounts.get(account_id if account_id is not None else -1, (f"Account {account_id}", None))[0]
    if scope == "account":
        return account
    if scope == "strategy":
        return f"{strategy} · {'Paper' if mode == 'paper' else 'all live accounts'}"
    if scope == "strategy_account":
        return f"{strategy} · {account}"
    return "Paper" if mode == "paper" else "All live accounts"


async def read_series(
    db: Db,
    scope: Scope = "all",
    mode: Mode = "live",
    currency: str = "INR",
    interval: str = "1m",
    strategy_id: int | None = None,
    account_id: int | None = None,
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
    days: Annotated[int | None, Query(ge=1, le=MAX_DAYS)] = None,
    run_id: str | None = None,
    count_from: CountFrom = "entry",
) -> dict[str, Any]:
    currency = currency.upper()
    if currency not in pnl.DIGITS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "currency must be INR or USD.")
    if run_id and scope not in ("strategy", "strategy_account"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "run_id needs scope strategy or strategy_account."
        )
    if interval not in series.INTERVALS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"interval must be one of {', '.join(series.INTERVALS)}.",
        )
    if scope in ("account", "strategy_account"):
        if account_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "This scope needs account_id.")
        mode = _mode_of(await queries.broker_of_account(db, account_id))
    if scope in ("strategy", "strategy_account") and strategy_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "This scope needs strategy_id.")
    run = await _run(db, strategy_id or 0, run_id) if run_id else None
    if run is not None:
        run_mode: Mode = "paper" if run.mode == "paper" else "live"
        if scope == "strategy":
            mode = run_mode
        elif mode != run_mode:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"That run was {run_mode}; pick a {run_mode} account."
            )
    rate = await usd_rate(db, currency)
    where = _filters(scope, mode, currency, strategy_id, account_id, rate)
    today = pnl.today()
    end_at = _when(end, "to") if run is None else run.ended_at
    last = _day(end_at) if end_at is not None else today
    start_at: date | datetime | None
    if run is not None:
        start_at = run.started_at
    elif start == "all":
        earliest = await queries.earliest_day_until(db, where, last)
        start_at = earliest or last
    elif days is not None and start is None:
        start_at = (await _shared_days(db, last, days))[-1]
    else:
        start_at = _when(start, "from")
    first = _day(start_at) if start_at is not None else last
    if first > last:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "from is after to.")
    if (last - first).days > MAX_DAYS:
        first = last - timedelta(days=MAX_DAYS)
    rows = await _rows(db, where, first, last, rate)
    carry = await _carry(db, where, first, rate)
    accounts, strategies = await _names(db)
    await db.commit()
    daily = count_from == "today" and run is None
    points = series.minutes(rows, pnl.DIGITS[currency], carry, daily)
    if run is not None:
        points = series.since(points, run.started_at, run.ended_at, pnl.DIGITS[currency])
    try:
        bars = series.resample(points, interval)
    except series.TooManyBars as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"That is more than {series.MAX_BARS:,} bars. Pick a longer interval or a shorter range.",
        ) from exc
    bars = series.window(
        bars,
        start_at if isinstance(start_at, datetime) else None,
        end_at if isinstance(end_at, datetime) else None,
        interval,
    )
    last_bar = bars[-1] if bars else None
    return {
        "scope": scope,
        "mode": mode,
        "currency": currency,
        "usd_inr": rate,
        "interval": interval,
        "count_from": "today" if daily else "entry",
        "strategy_id": strategy_id,
        "account_id": account_id,
        "run_id": run_id or None,
        "label": _label(scope, mode, strategy_id, account_id, accounts, strategies)
        + (f" · {_run_label(run)}" if run is not None else ""),
        "from": first.isoformat(),
        "to": last.isoformat(),
        "today": today.isoformat(),
        "bars": _out(bars),
        "days": _out(series.days(bars)),
        "last": None
        if last_bar is None
        else {
            "at": _iso(points[-1].at if points else last_bar["at"]),
            "close": last_bar["close"],
            "booked": last_bar["booked"],
            "open_pnl": last_bar["open_pnl"],
            "open_legs": last_bar["open_legs"],
        },
    }


async def read_scopes(db: Db) -> dict[str, Any]:
    result = await queries.scope_spans(db)
    found = list(result.all())
    if await usd_rate(db, "INR") is not None:
        found += [(sid, aid, "INR", first, last) for sid, aid, currency, first, last in found if currency == "USD"]
    accounts, strategies = await _names(db)
    recent = await _shared_days(db, pnl.today(), RECENT_DAYS)
    await db.commit()
    return scopes(found, accounts, strategies, pnl.today(), recent)


def _span(target: dict, first: date, last: date) -> None:
    target["first_day"] = min(target.get("first_day") or first, first)
    target["last_day"] = max(target.get("last_day") or last, last)


def scopes(
    found: list[tuple[int, int, str, date, date]],
    accounts: dict[int, tuple[str, str | None]],
    strategies: dict[int, str],
    today: date,
    recent: list[date] | None = None,
) -> dict[str, Any]:
    modes: dict[str, dict[str, Any]] = {"live": {}, "paper": {}}
    by_account: dict[int, dict[str, Any]] = {}
    by_strategy: dict[int, dict[str, Any]] = {}
    pairs = []
    for strategy_id, account_id, currency, first, last in found:
        label, broker = accounts.get(account_id, (f"Account {account_id}", None))
        mode = _mode_of(broker)
        _span(modes[mode].setdefault(currency, {"currency": currency}), first, last)
        account = by_account.setdefault(
            account_id,
            {
                "account_id": account_id,
                "label": label,
                "broker": broker,
                "mode": mode,
                "exists": account_id in accounts,
                "currencies": [],
            },
        )
        _span(account, first, last)
        if currency not in account["currencies"]:
            account["currencies"].append(currency)
        strategy = by_strategy.setdefault(
            strategy_id,
            {
                "strategy_id": strategy_id,
                "name": strategies.get(strategy_id, f"Strategy {strategy_id}"),
                "exists": strategy_id in strategies,
                "modes": [],
                "currencies": [],
                "account_ids": [],
            },
        )
        _span(strategy, first, last)
        for name, value in (("modes", mode), ("currencies", currency), ("account_ids", account_id)):
            if value not in strategy[name]:
                strategy[name].append(value)
        pairs.append(
            {
                "strategy_id": strategy_id,
                "account_id": account_id,
                "currency": currency,
                "mode": mode,
                "first_day": first,
                "last_day": last,
            }
        )
    order = ("INR", "USD")
    for item in (*by_account.values(), *by_strategy.values()):
        item["currencies"].sort(key=order.index)
    for item in by_strategy.values():
        item["modes"].sort(key=("live", "paper").index)
        item["account_ids"].sort()
    return {
        "today": today.isoformat(),
        "recent_days": [day.isoformat() for day in recent or [today]],
        "modes": {
            mode: _out(sorted(values.values(), key=lambda v: order.index(v["currency"])))
            for mode, values in modes.items()
        },
        "accounts": _out(
            sorted(by_account.values(), key=lambda a: (a["mode"] == "paper", str(a["label"]).lower()))
        ),
        "strategies": _out(sorted(by_strategy.values(), key=lambda s: str(s["name"]).lower())),
        "pairs": _out(sorted(pairs, key=lambda p: (p["strategy_id"], p["account_id"], p["currency"]))),
    }


def _figure(points: list[series.Minute]) -> dict[str, Any]:
    last = points[-1]
    totals = [p.total for p in points]
    return {
        "close": last.total,
        "booked": last.booked,
        "open_pnl": last.open,
        "open_legs": last.open_legs,
        "high": max(totals),
        "low": min(totals),
        "stale": last.stale,
        "at": _iso(last.at),
        "spark": series.spark(points),
    }


def board(
    rows: list[series.Row], digits: int, carry: series.Carry | None = None, daily: bool = False
) -> dict[str, Any]:
    def figure(found: list[series.Row], part: int, key: int) -> dict[str, Any]:
        own = {name: held for name, held in (carry or {}).items() if name[part] == key}
        return _figure(series.minutes(found, digits, own, daily))

    by_strategy: dict[int, list[series.Row]] = defaultdict(list)
    by_account: dict[int, list[series.Row]] = defaultdict(list)
    for row in rows:
        by_strategy[row.key[0]].append(row)
        by_account[row.key[1]].append(row)
    total = series.minutes(rows, digits, carry, daily)
    return {
        "total": _figure(total) if total else None,
        "strategies": {key: figure(found, 0, key) for key, found in by_strategy.items()},
        "accounts": {key: figure(found, 1, key) for key, found in by_account.items()},
        "links": {key: sorted({row.key[1] for row in found}) for key, found in by_strategy.items()},
    }


async def read_today(
    db: Db,
    mode: Mode = "live",
    currency: str = "INR",
    day: Annotated[date | None, Query(alias="date")] = None,
    count_from: CountFrom = "entry",
) -> dict[str, Any]:
    currency = currency.upper()
    if currency not in pnl.DIGITS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "currency must be INR or USD.")
    rate = await usd_rate(db, currency)
    where = _filters("all", mode, currency, None, None, rate)
    today = pnl.today()
    if day is None:
        recent = await _recent_days(db, where, today, 1)
        day = recent[0] if recent else today
    daily = count_from == "today"
    rows = await _rows(db, where, day, day, rate)
    carry = await _carry(db, where, day, rate) if daily else None
    accounts, strategies = await _names(db)
    await db.commit()
    found = board(rows, pnl.DIGITS[currency], carry, daily)
    return {
        "mode": mode,
        "currency": currency,
        "count_from": count_from,
        "day": day.isoformat(),
        "today": today.isoformat(),
        "total": found["total"],
        "strategies": sorted(
            (
                {
                    "strategy_id": key,
                    "name": strategies.get(key, f"Strategy {key}"),
                    "account_ids": found["links"][key],
                    **figure,
                }
                for key, figure in found["strategies"].items()
            ),
            key=lambda item: -abs(item["close"]),
        ),
        "accounts": sorted(
            (
                {
                    "account_id": key,
                    "label": accounts.get(key, (f"Account {key}", None))[0],
                    "broker": accounts.get(key, (f"Account {key}", None))[1],
                    **figure,
                }
                for key, figure in found["accounts"].items()
            ),
            key=lambda item: str(item["label"]).lower(),
        ),
    }


async def read_price(
    request: Request,
    key: str | None = Query(None, max_length=40),
    underlying: str | None = Query(None, max_length=40),
    segment: str | None = Query(None, max_length=20),
    interval: str = "1m",
    start: Annotated[str | None, Query(alias="from", max_length=10)] = None,
    end: Annotated[str | None, Query(alias="to", max_length=10)] = None,
) -> dict[str, Any]:
    if interval not in series.INTERVALS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"interval must be one of {', '.join(series.INTERVALS)}.",
        )
    if bool(key) == bool(underlying):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Give either key or underlying.")
    if key:
        found = await history.candles_data(request, key, start, end, PRICE_LIMIT)
        label = found["key"]
    else:
        found = await history.continuous_data(request, underlying or "", 1, segment, start, end, PRICE_LIMIT)
        label = found["symbol"]
    candles = [
        (datetime.fromtimestamp(row["minute"] / 1000, UTC), float(row["close"]))
        for row in found["candles"]
        if row.get("close") is not None
    ]
    return {"label": label, "interval": interval, "bars": _out(series.prices(candles, interval))}
