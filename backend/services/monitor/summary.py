from __future__ import annotations

import time
from datetime import datetime
from datetime import time as clock
from typing import Any

from fastapi import Request

from brokers import BROKERS
from core.messaging.messaging import STREAM_STATUS
from core.scheduling.market_calendar import IST

from ...database import monitor_summary as queries
from ...database.session import utcnow
from ...models import Order
from ...nats import strategies as strategies_module
from ..accounts.account_limits import hit_name, hit_text, limit_hit
from ..accounts.accounts_sessions import account_disabled, session_active
from ..strategies import pnl, strategies_legs, strategies_read
from ..strategies import spec as spec_module
from ..strategies.spec import kind_mode, strategy_kind
from ..strategies.strategy_schedule_plan import strategy_market, strategy_segment, strategy_symbol
from ..trading.orders import UNCONFIRMED
from .day_pnl import Starts, day_starts, today_amounts

STREAM_CACHE_SECONDS = 5.0
STALE_TICK_SECONDS = 30.0
ACTIVE = ("starting", "running", "waiting", "stopping")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def money() -> dict[str, Any]:
    """P&L from entry, and under "day" the part of it made today."""
    return {"open": 0.0, "booked": 0.0, "total": 0.0, "stale": False, "day": _amounts()}


def _amounts() -> dict[str, Any]:
    return {"open": 0.0, "booked": 0.0, "total": 0.0, "stale": False}


def add_line(target: dict[str, Any], line: dict[str, Any]) -> None:
    add_money(target, line["open"], line["booked"])
    add_money(target["day"], line["day_open"], line["day_booked"])


def add_all(target: dict[str, Any], item: dict[str, Any]) -> None:
    for into, found in ((target, item), (target["day"], item["day"])):
        add_money(into, None if found["stale"] else found["open"], found["booked"])


def add_money(target: dict[str, Any], open_value: float | None, booked: float) -> None:
    if open_value is None:
        target["stale"] = True
    else:
        target["open"] += open_value
    target["booked"] += booked
    target["total"] = target["open"] + target["booked"]


def rounded(values: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out = {}
    for currency, item in values.items():
        digits = pnl.DIGITS.get(currency, 2)
        out[currency] = {**_rounded(item, digits), "day": _rounded(item["day"], digits)}
    return out


def _rounded(item: dict[str, Any], digits: int) -> dict[str, Any]:
    return {
        "open": round(item["open"], digits),
        "booked": round(item["booked"], digits),
        "total": round(item["total"], digits),
        "stale": item["stale"],
    }


def account_lines(leg: dict[str, Any], starts: Starts, today: str):
    currency = leg.get("currency") or "INR"
    digits = pnl.DIGITS.get(currency, 2)
    for account in leg.get("accounts") or []:
        try:
            account_id = int(account.get("account_id"))
        except (TypeError, ValueError):
            continue
        entered = _number(account.get("entered")) or 0.0
        exited = _number(account.get("exited")) or 0.0
        held = max(0.0, entered - exited)
        booked = pnl.account_booked(leg.get("side"), account, leg.get("lot_size"), digits)
        open_value = _number(account.get("open_pnl")) if held > 0 else 0.0
        day_open, day_booked = today_amounts(leg, account, starts, today, held, open_value, booked)
        yield {
            "account_id": account_id,
            "held": held,
            "open": open_value,
            "booked": booked,
            "day_open": day_open,
            "day_booked": day_booked,
            "error": account.get("error"),
            "exit_failed": bool(account.get("exit_failed")),
            "currency": currency,
        }


async def stream_status(request: Request) -> dict[str, Any] | None:
    cache = getattr(request.app.state, "monitor_stream_cache", None)
    now = time.monotonic()
    if cache and now - cache[0] < STREAM_CACHE_SECONDS:
        return cache[1]
    data = await strategies_module._ask(request, STREAM_STATUS, {}, 1.5)
    status = None
    if data and data.get("ok"):
        schedule = data.get("schedule") or {}
        status = {
            "state": data.get("state"),
            "running": bool(data.get("running")),
            "market_open": bool(schedule.get("open")),
            "ticks_per_s": data.get("ticks_per_s"),
            "message": data.get("message"),
            "connections": [
                {
                    "label": c.get("label"),
                    "broker": c.get("broker"),
                    "state": c.get("state"),
                    "instruments": c.get("instruments"),
                    "last_tick_age": c.get("last_tick_age"),
                    "error": c.get("error"),
                }
                for c in data.get("connections") or []
            ],
        }
    request.app.state.monitor_stream_cache = (now, status)
    return status


def broker_name(broker: str | None) -> str:
    spec = BROKERS.get(broker or "")
    return spec.spec.name if spec else (broker or "")


def account_label(account: dict[str, Any]) -> str:
    return str(account.get("label") or f"Account {account.get('account_id')}")


def held_accounts(leg: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        account
        for account in leg.get("accounts") or []
        if isinstance(account, dict)
        and (_number(account.get("entered")) or 0) - (_number(account.get("exited")) or 0) > 0
    ]


def no_price_issues(legs: list[dict[str, Any]], now_ms: int) -> list[dict[str, Any]]:
    stale: dict[str, list[dict[str, Any]]] = {}
    for leg in legs:
        if leg.get("no_price_since_ms") and pnl.is_open(leg):
            stale.setdefault(str(leg.get("instrument") or ""), []).append(leg)
    issues = []
    for instrument, group in stale.items():
        since = min(int(leg["no_price_since_ms"]) for leg in group)
        name = group[0].get("symbol") or group[0].get("display") or instrument
        parts = []
        bare = False
        for leg in group:
            held = held_accounts(leg)
            resting = [account_label(a) for a in held if a.get("stop_state") == "working"]
            bare = bare or len(resting) < len(held) or not held
            where = (
                f"broker stop resting in {', '.join(resting)}"
                + ("" if len(resting) == len(held) else f", none in {len(held) - len(resting)} more")
                if resting
                else "no broker stop resting"
            )
            parts.append(f"{leg.get('strategy_name') or 'Strategy'} · {leg.get('name') or name}: {where}")
        issues.append(
            {
                "severity": "critical" if bare else "warning",
                "kind": "no_price",
                "title": f"No price for {name}",
                "detail": f"No tick for {max(now_ms - since, 0) // 1000} s. "
                + "; ".join(parts)
                + ". The stop, target and trailing of these legs are frozen until prices return.",
                "instrument": instrument,
                "since_ms": since,
                **(
                    {"strategy_id": int(group[0]["strategy_id"])}
                    if len({str(leg.get("strategy_id")) for leg in group}) == 1
                    and str(group[0].get("strategy_id") or "").isdigit()
                    else {}
                ),
            }
        )
    return issues


def net_text(net: int) -> str:
    return "nothing" if net == 0 else f"{'BUY' if net > 0 else 'SELL'} {abs(net)}"


def mismatch_issues(legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: dict[tuple[int, str], list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for leg in legs:
        for account in leg.get("accounts") or []:
            if isinstance(account, dict) and isinstance(account.get("broker_mismatch"), dict):
                key = (
                    int(account.get("account_id") or 0),
                    str(account["broker_mismatch"].get("instrument") or ""),
                )
                found.setdefault(key, []).append((leg, account))
    issues = []
    for (account_id, instrument), members in found.items():
        leg, account = members[0]
        mismatch = account["broker_mismatch"]
        name = mismatch.get("symbol") or leg.get("symbol") or instrument
        average = mismatch.get("broker_avg")
        broker = net_text(int(mismatch.get("broker_net") or 0)) + (
            f" at {average}" if average is not None else ""
        )
        names = "; ".join(
            f"{item.get('strategy_name') or 'Strategy'} · {item.get('name') or item.get('symbol')}"
            for item, _ in members
        )
        issues.append(
            {
                "severity": "critical",
                "kind": "position_mismatch",
                "title": f"{account_label(account)}: {name} differs at the broker",
                "detail": f"Our legs hold {net_text(int(mismatch.get('legs_net') or 0))}, the broker shows {broker}. "
                f"Legs: {names}. If it was closed at the broker, use Mark flat on the leg's account; a stop order "
                f"still working there would open a new position if triggered.",
                "account_id": account_id,
                "instrument": instrument,
                **(
                    {"strategy_id": int(leg["strategy_id"])}
                    if len({str(item.get("strategy_id")) for item, _ in members}) == 1
                    and str(leg.get("strategy_id") or "").isdigit()
                    else {}
                ),
            }
        )
    return issues


def unconfirmed_issues(orders: list[Order], accounts: dict[int, Any]) -> list[dict[str, Any]]:
    issues = []
    for order in orders:
        if (order.error or {}).get("kind") != UNCONFIRMED:
            continue
        account = accounts.get(order.account_id)
        label = account.label if account is not None else f"Account {order.account_id}"
        broker = broker_name(order.broker)
        name = order.instrument_name or order.instrument
        unit = order.quantity_unit[:-1] if order.quantity == 1 and order.quantity_unit.endswith("s") else order.quantity_unit
        issues.append(
            {
                "severity": "critical",
                "kind": "unconfirmed_order",
                "title": f"{label}: {broker} hasn't confirmed an order",
                "detail": f"{order.side} {order.quantity} {unit} {name}: no answer from {broker} and not in its "
                f"order book. Check {broker}; if it isn't there, use Not at broker on Orders. Volrix keeps looking "
                f"until the end of the day and sends nothing else for it meanwhile ({order.intent_id}).",
                "account_id": order.account_id,
                "intent_id": order.intent_id,
                **({"strategy_id": int(order.strategy_id)} if str(order.strategy_id or "").isdigit() else {}),
            }
        )
    return issues


async def build(request: Request, db) -> dict[str, Any]:
    now = utcnow()
    today = pnl.today()
    strategies = list(await queries.strategies_by_name(db))
    links = await strategies_read._links(db, [s.id for s in strategies])
    accounts = await strategies_read._broker_accounts(db)
    rows = list(await queries.legs_of_day_or_open(db, today, datetime.combine(today, clock(0), tzinfo=IST)))
    legs = await strategies_legs.leg_outs(request, db, [row.snapshot for row in rows])
    open_orders = list(await queries.open_orders(db))
    await db.commit()
    starts = await day_starts(request.app, legs, today.isoformat())

    by_strategy: dict[str, list[dict[str, Any]]] = {}
    for leg in legs:
        by_strategy.setdefault(str(leg.get("strategy_id")), []).append(leg)

    account_book: dict[int, dict[str, Any]] = {}

    def book(account_id: int) -> dict[str, Any]:
        if account_id not in account_book:
            account = accounts.get(account_id)
            broker = None if account is None else account.broker
            account_book[account_id] = {
                "account_id": account_id,
                "label": account.label if account else f"Account {account_id}",
                "broker": broker,
                "broker_name": broker_name(broker),
                "mode": "paper" if pnl.is_paper(broker) else "live",
                "logged_in": bool(account and session_active(account)),
                "disabled": bool(account and account_disabled(account)),
                "limit_hit": hit_name(hit) if account and (hit := limit_hit(account)) else None,
                "money": {},
                "open_legs": 0,
                "strategies": {},
                "running_strategies": 0,
            }
        return account_book[account_id]

    strategy_rows = []
    issues: list[dict[str, Any]] = []
    totals = {"live": {}, "paper": {}}

    brokers = strategies_read.brokers_of(accounts)
    for strategy in strategies:
        kind = strategy_kind(links.get(strategy.id, []), brokers)
        mode = kind_mode(kind)
        running = strategy.desired_state == "running" or strategy.state in ACTIVE
        strategy_legs = by_strategy.get(str(strategy.id), [])
        per_account: dict[int, dict[str, Any]] = {}
        open_legs = sum(1 for leg in strategy_legs if pnl.is_open(leg))
        waiting = sum(1 for leg in strategy_legs if pnl.is_waiting(leg))
        attention = [leg for leg in strategy_legs if leg.get("attention") and not leg.get("final")]
        strategy_money: dict[str, dict[str, Any]] = {}
        for leg in strategy_legs:
            for line in account_lines(leg, starts, today.isoformat()):
                currency = line["currency"]
                slot = per_account.setdefault(
                    line["account_id"], {"money": {}, "held": 0.0, "legs": 0, "errors": []}
                )
                add_line(slot["money"].setdefault(currency, money()), line)
                slot["held"] += line["held"]
                slot["legs"] += int(line["held"] > 0)
                if line["error"] and (line["held"] > 0 or line["exit_failed"]):
                    slot["errors"].append(f"{leg.get('symbol') or leg.get('instrument')}: {line['error']}")
                add_line(strategy_money.setdefault(currency, money()), line)
        link_rows = {link.account_id: link for link in links.get(strategy.id, [])}
        shown_ids = list(link_rows)
        for account_id in per_account:
            if account_id not in shown_ids:
                shown_ids.append(account_id)
        account_rows = []
        for account_id in shown_ids:
            link = link_rows.get(account_id)
            slot = per_account.get(account_id, {"money": {}, "held": 0.0, "legs": 0, "errors": []})
            target = book(account_id)
            for currency, item in slot["money"].items():
                add_all(target["money"].setdefault(currency, money()), item)
                add_all(totals[target["mode"]].setdefault(currency, money()), item)
            target["open_legs"] += slot["legs"]
            enabled = bool(link and link.enabled)
            trading = running and enabled
            if trading:
                target["running_strategies"] += 1
            multiplier = link.multiplier if link else None
            row = {
                "account_id": account_id,
                "label": target["label"],
                "broker": target["broker"],
                "linked": link is not None,
                "enabled": enabled,
                "multiplier": multiplier,
                "logged_in": target["logged_in"],
                "open_lots": slot["held"],
                "open_legs": slot["legs"],
                "money": rounded(slot["money"]),
                "errors": slot["errors"],
            }
            account_rows.append(row)
            if trading or slot["held"] > 0 or slot["money"]:
                target["strategies"][strategy.id] = {
                    "strategy_id": strategy.id,
                    "name": strategy.name,
                    "mode": mode,
                    "running": trading,
                    "multiplier": multiplier,
                    "open_legs": slot["legs"],
                    "open_lots": slot["held"],
                    "money": rounded(slot["money"]),
                }
            for message in slot["errors"]:
                issues.append(
                    {
                        "severity": "critical",
                        "kind": "account_error",
                        "title": f"{strategy.name} on {target['label']}",
                        "detail": message,
                        "strategy_id": strategy.id,
                        "account_id": account_id,
                    }
                )
        strategy_rows.append(
            {
                "id": strategy.id,
                "name": strategy.name,
                "mode": mode,
                "kind": kind,
                "state": strategy.state,
                "state_message": strategy.state_message,
                "desired_state": strategy.desired_state,
                "running": running,
                "entries_paused": bool(strategy.entries_paused),
                "autorun": strategy.autorun is not False,
                "symbol": str((strategy.params or {}).get("symbol") or ""),
                "market": strategy_market(
                    strategy_symbol(strategy.params or {}), strategy_segment(strategy.params or {})
                ),
                "currency": spec_module.strategy_currency(strategy.params),
                "last_candle": strategy.last_candle,
                "open_legs": open_legs,
                "waiting_legs": waiting,
                "attention": len(attention),
                "money": rounded(strategy_money),
                "accounts": account_rows,
            }
        )
        if strategy.desired_state == "running" and strategy.state in ("crashed", "error"):
            issues.append(
                {
                    "severity": "critical",
                    "kind": "strategy_down",
                    "title": f"{strategy.name} has {strategy.state}",
                    "detail": strategy.state_message or "",
                    "strategy_id": strategy.id,
                }
            )
        if attention:
            issues.append(
                {
                    "severity": "critical",
                    "kind": "leg_attention",
                    "title": f"{strategy.name}: {len(attention)} leg{'s' if len(attention) > 1 else ''} need attention",
                    "detail": "; ".join(
                        str(leg.get("attention")) for leg in attention[:3] if leg.get("attention")
                    ),
                    "strategy_id": strategy.id,
                }
            )
        if running:
            for account_id, link in link_rows.items():
                account = accounts.get(account_id)
                if link.enabled and account is not None and not session_active(account):
                    issues.append(
                        {
                            "severity": "critical",
                            "kind": "logged_out",
                            "title": f"{account.label} isn't logged in",
                            "detail": f"{strategy.name} can't place orders there.",
                            "strategy_id": strategy.id,
                            "account_id": account_id,
                        }
                    )
        if running and strategy.entries_paused:
            issues.append(
                {
                    "severity": "info",
                    "kind": "paused",
                    "title": f"{strategy.name}: new entries paused",
                    "detail": "Open legs keep their stops, targets and exits.",
                    "strategy_id": strategy.id,
                }
            )

    for account in accounts.values():
        hit = limit_hit(account)
        if hit is None:
            continue
        issues.append(
            {
                "severity": "warning",
                "kind": "limit_hit",
                "title": f"{account.label} hit its {hit_name(hit)}",
                "detail": f"{hit_text(hit)} Volrix closes its strategy positions and lets no strategy "
                "enter there for the rest of the day.",
                "account_id": account.id,
            }
        )
    issues.extend(no_price_issues(legs, int(time.time() * 1000)))
    issues.extend(mismatch_issues(legs))
    issues.extend(unconfirmed_issues(open_orders, accounts))

    stream = await stream_status(request)
    if stream is not None and stream["market_open"]:
        if not stream["running"]:
            issues.append(
                {
                    "severity": "critical",
                    "kind": "stream",
                    "title": "The data stream isn't running",
                    "detail": stream.get("message") or "",
                }
            )
        for connection in stream["connections"]:
            age = connection.get("last_tick_age")
            if connection.get("error") or (age is not None and age > STALE_TICK_SECONDS):
                issues.append(
                    {
                        "severity": "warning",
                        "kind": "stream",
                        "title": f"Feed from {connection.get('label')} is {'failing' if connection.get('error') else 'stale'}",
                        "detail": connection.get("error") or f"No tick for {int(age)} s.",
                    }
                )

    merged: dict[tuple, dict[str, Any]] = {}
    for issue in issues:
        key = (
            issue["kind"],
            issue.get("account_id"),
            issue["title"] if issue["kind"] != "logged_out" else None,
        )
        if key in merged and issue["kind"] == "logged_out":
            merged[key]["detail"] = (
                merged[key]["detail"].replace(" can't place orders there.", "") + f", {issue['detail']}"
            )
            continue
        merged.setdefault(key, issue)
    order = {"critical": 0, "warning": 1, "info": 2}
    issue_list = sorted(merged.values(), key=lambda item: order.get(item["severity"], 3))

    account_list = []
    for item in account_book.values():
        account_list.append(
            {
                **item,
                "money": rounded(item["money"]),
                "strategies": sorted(item["strategies"].values(), key=lambda row: row["name"]),
            }
        )
    account_list.sort(key=lambda row: (row["mode"] == "paper", row["label"].lower()))
    return {
        "at": now.astimezone(IST).isoformat(timespec="milliseconds"),
        "server_time_ms": int(time.time() * 1000),
        "today": today.isoformat(),
        "totals": {key: rounded(value) for key, value in totals.items()},
        "accounts": account_list,
        "strategies": strategy_rows,
        "legs": [pnl.leg_row(leg) for leg in legs],
        "issues": issue_list,
        "stream": stream,
    }
