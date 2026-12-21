from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from fastapi import HTTPException, Request, status

from core.messaging.messaging import ORDER_CANCEL

from ...database import kill_switch as queries
from ...database.session import Db, read_session, utcnow, write_session
from ...models import Leg
from ...nats.orders_publish import Unreceived, _publish
from ...schemas import strategies as strategies_module
from ...schemas.kill_switch import (
    KillAccount,
    KillDisable,
    KillExit,
    KillFailure,
    KillIn,
    KillOut,
    KillResult,
    KillStop,
)
from ..accounts.accounts_sessions import account_disabled, session_active
from ..strategies import strategies_legs, strategies_read, strategies_runs
from ..strategies.strategy_controls import push_controls
from ..updates import post_update

log = logging.getLogger("volrix.monitor")

PAPER = "paper"


def _held(entry: dict[str, Any]) -> float:
    try:
        return float(entry.get("entered") or 0) - float(entry.get("exited") or 0)
    except (TypeError, ValueError):
        return 0.0


def _account_id(entry: Any) -> int | None:
    try:
        return int(entry.get("account_id"))
    except (AttributeError, TypeError, ValueError):
        return None


def _open_pairs(legs: list[Leg], chosen: set[int]) -> list[tuple[str, int]]:
    pairs: dict[tuple[str, int], None] = {}
    for leg in legs:
        snapshot = leg.snapshot or {}
        for entry in [
            *(snapshot.get("accounts") or []),
            *((snapshot.get("execution") or {}).get("accounts") or []),
        ]:
            account_id = _account_id(entry)
            if account_id in chosen:
                pairs.setdefault((str(leg.strategy_id), account_id))
    return list(pairs)


def _strategy_name(names: dict[int, str], key: str) -> str:
    return names.get(int(key), f"Strategy {key}") if key.isdigit() else key


async def _plan(db, body: KillIn) -> tuple[KillOut, dict[tuple[str, int], str]]:
    accounts = {row.id: row for row in await queries.accounts_by_label(db)}
    unknown = sorted(set(body.account_ids) - set(accounts))
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"No such account: {', '.join(str(i) for i in unknown)}."
        )
    chosen = set(body.account_ids) or set(accounts)
    every = chosen == set(accounts)
    strategies = {
        row.id: row
        for row in await queries.strategies(db)
        if strategies_read.is_running(row) and row.state != "stopping"
    }
    names = {row.id: row.name for row in await queries.strategies(db)}
    links: dict[int, list[int]] = {}
    for link in await queries.enabled_links(db):
        links.setdefault(link.strategy_id, []).append(link.account_id)
    legs = list(await queries.open_legs(db))
    held: list[tuple[Leg, int, float]] = []
    for leg in legs:
        for entry in (leg.snapshot or {}).get("accounts") or []:
            account_id = _account_id(entry)
            if account_id is None:
                continue
            lots = _held(entry)
            if lots > 0:
                held.append((leg, account_id, lots))
    squaring = body.action == "stop_squareoff"
    stop: list[KillStop] = []
    disable: list[KillDisable] = []
    for strategy_id, strategy in sorted(strategies.items(), key=lambda item: item[1].name.lower()):
        enabled = sorted(links.get(strategy_id, []))
        inside = [i for i in enabled if i in chosen]
        if not enabled or len(inside) == len(enabled):
            own = {account_id for leg, account_id, _ in held if leg.strategy_id == str(strategy_id)}
            stop.append(
                KillStop(
                    strategy_id=strategy_id,
                    name=strategy.name,
                    account_ids=enabled,
                    square_off=squaring and own <= chosen,
                )
            )
        elif inside:
            disable.append(
                KillDisable(
                    strategy_id=strategy_id,
                    name=strategy.name,
                    account_ids=inside,
                    keeps=[accounts[i].label for i in enabled if i not in chosen and i in accounts],
                )
            )
    by_strategy = {str(item.strategy_id) for item in stop if item.square_off}
    exits: list[KillExit] = []
    kept = 0
    for leg, account_id, lots in held:
        if account_id not in chosen:
            continue
        if not squaring:
            kept += 1
            continue
        key = str(leg.strategy_id)
        exits.append(
            KillExit(
                uid=leg.uid,
                symbol=leg.symbol or leg.instrument,
                strategy_id=key,
                strategy=_strategy_name(names, key),
                account_id=account_id,
                account=accounts[account_id].label if account_id in accounts else f"Account {account_id}",
                lots=round(lots, 6),
                by_strategy=key in by_strategy,
            )
        )
    running_on: dict[int, int] = {}
    for strategy_id in strategies:
        for account_id in links.get(strategy_id, []):
            running_on[account_id] = running_on.get(account_id, 0) + 1
    open_on: dict[int, int] = {}
    for _, account_id, _ in held:
        open_on[account_id] = open_on.get(account_id, 0) + 1
    out = KillOut(
        action=body.action,
        every_account=every,
        confirmed=False,
        accounts=[
            KillAccount(
                account_id=row.id,
                label=row.label,
                broker=row.broker,
                mode="paper" if row.broker == PAPER else "live",
                logged_in=row.broker == PAPER or session_active(row),
                disabled=account_disabled(row),
                running_strategies=running_on.get(row.id, 0),
                open_legs=open_on.get(row.id, 0),
                selected=row.id in chosen,
            )
            for row in accounts.values()
        ],
        stop=stop,
        disable=disable,
        exits=exits,
        legs_kept=kept,
    )
    return out, {pair: _strategy_name(names, pair[0]) for pair in _open_pairs(legs, chosen)}


def _legs_calls(
    plan: KillOut, chosen: set[int], squaring: bool, open_pairs: dict[tuple[str, int], str]
) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    calls: list[tuple[str, dict[str, Any]]] = []
    whats: list[str] = []
    squared = {str(item.strategy_id) for item in plan.stop if item.square_off}
    for item in plan.stop:
        if item.square_off:
            calls.append(
                (
                    "squareoff",
                    {
                        "strategy_id": str(item.strategy_id),
                        "remark": "Squared off from the app.",
                        "reason": "squareoff",
                    },
                )
            )
            whats.append(f"Square off {item.name}")
    pairs: dict[tuple[str, int], bool] = {}
    names: dict[str, str] = {}
    for (strategy_id, account_id), name in open_pairs.items():
        names[strategy_id] = name
        if strategy_id not in squared:
            pairs.setdefault((strategy_id, account_id), squaring)
    for item in plan.stop:
        names[str(item.strategy_id)] = item.name
        for account_id in item.account_ids:
            if account_id in chosen:
                pairs.setdefault((str(item.strategy_id), account_id), False)
    for item in plan.disable:
        names[str(item.strategy_id)] = item.name
        for account_id in item.account_ids:
            pairs.setdefault((str(item.strategy_id), account_id), False)
    for leg in plan.exits:
        names.setdefault(leg.strategy_id, leg.strategy)
        if leg.strategy_id not in squared:
            pairs[(leg.strategy_id, leg.account_id)] = squaring
    labels = {account.account_id: account.label for account in plan.accounts}
    for (strategy_id, account_id), squareoff in pairs.items():
        calls.append(
            (
                "stop_account",
                {
                    "strategy_id": strategy_id,
                    "account_id": account_id,
                    "squareoff": squareoff,
                    "reason": "stopped by the kill switch",
                },
            )
        )
        label = labels.get(account_id, f"Account {account_id}")
        verb = "Stop and exit" if squareoff else "Stop"
        whats.append(f"{verb} {names.get(strategy_id, strategy_id)} on {label}")
    return calls, whats


async def _cancel_open(request: Request, account_id: int) -> str | None:
    messaging = getattr(request.app.state, "messaging", None)
    if messaging is None or not getattr(messaging, "connected", False):
        return "The order engine isn't reachable (NATS is down)."
    try:
        await _publish(
            request,
            ORDER_CANCEL.format(account_id=account_id),
            {"all": True, "account_id": account_id},
            f"cancelall:{account_id}:{uuid.uuid4().hex}",
        )
    except HTTPException as exc:
        return str(exc.detail)
    except Unreceived:
        return "Couldn't confirm that the engine received the cancel."
    return None


async def _stop(item: KillStop, request: Request, db, unpause: bool) -> KillFailure | None:
    async with write_session(db) as writer:
        try:
            await strategies_runs.stop_strategy(
                item.strategy_id, request, writer, strategies_module.StopIn(squareoff=False)
            )
        except HTTPException as exc:
            await writer.rollback()
            return KillFailure(what=f"Stop {item.name}", message=str(exc.detail))
        if unpause:
            strategy = await queries.strategy_by_id(writer, item.strategy_id)
            if strategy is not None:
                strategy.entries_paused = False
                await writer.commit()
    return None


async def kill_switch(body: KillIn, request: Request, db: Db) -> KillOut:
    async with read_session(db) as reader:
        plan, open_pairs = await _plan(reader, body)
    if not body.confirm:
        return plan
    failures: list[KillFailure] = []
    redis = strategies_read._redis(request)
    paused_here: set[int] = set()
    for item in plan.stop:
        strategy = await queries.strategy_by_id(db, item.strategy_id)
        if strategy is not None and not strategy.entries_paused:
            strategy.entries_paused = True
            strategy.updated_at = utcnow()
            paused_here.add(item.strategy_id)
    disabled = 0
    for item in plan.disable:
        for link in await queries.links_of(db, item.strategy_id, item.account_ids):
            link.enabled = False
            disabled += 1
        strategy = await queries.strategy_by_id(db, item.strategy_id)
        if strategy is not None:
            strategy.updated_at = utcnow()
    await db.commit()
    for strategy_id in {*paused_here, *(item.strategy_id for item in plan.disable)}:
        await push_controls(redis, db, strategy_id)

    chosen = [account.account_id for account in plan.accounts if account.selected]
    calls, whats = _legs_calls(plan, set(chosen), body.action == "stop_squareoff", open_pairs)
    replies, cancels = await asyncio.gather(
        strategies_legs.legs_many(request, calls), asyncio.gather(*(_cancel_open(request, a) for a in chosen))
    )
    ok: set[tuple[str, int | None]] = set()
    unstopped: set[tuple[str, int]] = set()
    symbols = {leg.uid: leg.symbol for leg in plan.exits}
    for (op, fields), what, reply in zip(calls, whats, replies, strict=True):
        if isinstance(reply, Exception):
            failures.append(KillFailure(what=what, message=strategies_legs.failure_text(reply)))
            continue
        ok.add((str(fields.get("strategy_id")), fields.get("account_id") if op == "stop_account" else None))
        failed = [str(uid) for uid in reply.get("failed") or []]
        if failed:
            unstopped.update((uid, fields["account_id"]) for uid in failed)
            legs = ", ".join(symbols.get(uid, uid) for uid in failed)
            failures.append(
                KillFailure(what=what, message=f"The leg handler failed on {legs}: act on it from Positions.")
            )
    for account_id, problem in zip(chosen, cancels, strict=True):
        if problem is not None:
            label = next(
                (a.label for a in plan.accounts if a.account_id == account_id), f"Account {account_id}"
            )
            failures.append(KillFailure(what=f"Cancel open orders on {label}", message=problem))
    good = [reply for reply in replies if not isinstance(reply, Exception)]
    if good:
        await strategies_legs.store_replies(db, good)
    requested = len(plan.exits)
    sent = sum(
        1
        for leg in plan.exits
        if (leg.strategy_id, None if leg.by_strategy else leg.account_id) in ok
        and (leg.by_strategy or (leg.uid, leg.account_id) not in unstopped)
    )

    outcomes = await asyncio.gather(
        *(_stop(item, request, db, item.strategy_id in paused_here) for item in plan.stop)
    )
    stopped = sum(1 for outcome in outcomes if outcome is None)
    failures.extend(outcome for outcome in outcomes if outcome is not None)

    accounts = [account.label for account in plan.accounts if account.selected]
    where = "every account" if plan.every_account else ", ".join(accounts)
    lines = [f"Stopped {stopped} of {len(plan.stop)} strateg{'y' if len(plan.stop) == 1 else 'ies'}."]
    if plan.disable:
        lines.append(
            "No new entries on "
            + "; ".join(f"{item.name} ({', '.join(item.keeps)} keep trading)" for item in plan.disable)
            + "."
        )
    if body.action == "stop_squareoff":
        lines.append(f"{sent} of {requested} exit(s) sent.")
    elif plan.legs_kept:
        lines.append(f"{plan.legs_kept} open leg(s) stay protected by their stops.")
    if failures:
        lines.append("Failed: " + "; ".join(f"{item.what}: {item.message}" for item in failures))
    await post_update(
        db,
        level="critical",
        category="orders",
        title=f"Kill switch on {where}: {'stop and square off' if body.action == 'stop_squareoff' else 'stop'}",
        message=" ".join(lines)[:900],
    )
    await db.commit()
    plan.confirmed = True
    plan.result = KillResult(
        stopped=stopped,
        disabled=disabled,
        exits_requested=requested,
        exits_sent=sent,
        failures=failures,
    )
    return plan
