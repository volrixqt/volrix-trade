from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from fastapi import HTTPException, Request, status

from brokers import BROKERS
from core.security.assignment import signed_reply
from core.strategies.controls import Controls, controls_key, pack

from ...database import strategy_controls as queries
from ...database.session import Db, ReadSessionLocal, read_session, utcnow
from ...exceptions.errors import FieldErrors
from ...models import Strategy, StrategyAccount
from ...nats.strategies import assignment_changed
from ...schemas import strategies as strategies_module
from ...schemas.strategy_controls import (
    BulkIn,
    BulkOut,
    BulkResult,
    ControlsOut,
    EntriesIn,
    LinkIn,
    LinkOut,
    LinkPatch,
)
from ..accounts.accounts_sessions import session_active
from ..updates import post_update
from . import strategies_read, strategies_runs, strategies_validation
from .spec import (
    AccountIn,
    account_error,
    clean_accounts,
    is_delta,
    kind_mode,
    strategy_kind,
)

log = logging.getLogger("volrix.strategies")

NEXT_ENTRIES = "From the next entry; open legs keep their size."


def controls_of(strategy: Strategy, links: list[StrategyAccount], brokers: dict[int, str]) -> Controls:
    return Controls(
        accounts=[
            {
                "account_id": link.account_id,
                "multiplier": link.multiplier,
                **({"leverage": link.leverage} if link.leverage else {}),
            }
            for link in links
            if link.enabled
        ],
        mode=kind_mode(strategy_kind(links, brokers)),
        paused=bool(strategy.entries_paused),
        autorun=strategy.autorun is not False,
    )


async def assignment_reply(request: dict[str, Any]) -> dict[str, Any]:
    nonce = str(request.get("nonce") or "")
    try:
        strategy_id = int(str(request.get("strategy_id") or ""))
    except ValueError:
        return {"ok": False, "error": "Say which strategy (strategy_id)."}
    async with ReadSessionLocal() as db:
        strategy = await queries.strategy_by_id(db, strategy_id)
        if strategy is None:
            return signed_reply(strategy_id, nonce, [], "paper", False)
        links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
        brokers = strategies_read.brokers_of(await strategies_read._broker_accounts(db))
    controls = controls_of(strategy, links, brokers)
    running = strategy.desired_state == "running"
    return signed_reply(strategy_id, nonce, controls.accounts, controls.mode, running)


async def controls_payload(db, strategy: Strategy) -> dict[str, str]:
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    brokers = strategies_read.brokers_of(await strategies_read._broker_accounts(db))
    return pack(controls_of(strategy, links, brokers))


_pushing: dict[int, asyncio.Lock] = {}


def _pushing_lock(strategy_id: int) -> asyncio.Lock:
    return _pushing.setdefault(strategy_id, asyncio.Lock())


async def push_controls(redis, db, strategy_id: int) -> None:
    await assignment_changed(strategy_id)
    if redis is None:
        return
    async with _pushing_lock(strategy_id):
        try:
            async with read_session(db) as reader:
                strategy = await queries.strategy_by_id(reader, strategy_id)
                payload = await controls_payload(reader, strategy) if strategy is not None else None
            if payload is not None:
                await redis.hset(controls_key(strategy_id), mapping=payload)
        except Exception as exc:
            log.warning(
                "Couldn't mirror the controls of strategy %s to Redis (%s)", strategy_id, type(exc).__name__
            )


async def mirror_controls(redis, db, strategy: Strategy) -> None:
    await db.commit()
    await push_controls(redis, db, strategy.id)


async def forget_controls(redis, strategy_id: int) -> None:
    await assignment_changed(strategy_id)
    if redis is None:
        return
    async with _pushing_lock(strategy_id):
        try:
            await redis.delete(controls_key(strategy_id))
        except Exception:
            pass


async def mirror_all(redis, db) -> int:
    ids = [strategy.id for strategy in await queries.all_strategies(db)]
    await db.commit()
    for strategy_id in ids:
        await push_controls(redis, db, strategy_id)
    return len(ids)


async def open_lots_by_account(db, strategy_id: int) -> dict[int, int]:
    held: dict[int, int] = {}
    for leg in await queries.open_legs_of(db, strategy_id):
        for account in (leg.snapshot or {}).get("accounts") or []:
            try:
                account_id = int(account.get("account_id"))
                lots = int(account.get("entered") or 0) - int(account.get("exited") or 0)
            except (TypeError, ValueError):
                continue
            if lots > 0:
                held[account_id] = held.get(account_id, 0) + lots
    return held


async def controls_out(db, strategy: Strategy, note: str = "") -> ControlsOut:
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    accounts = await strategies_read._broker_accounts(db)
    held = await open_lots_by_account(db, strategy.id)
    out = []
    for link in links:
        account = accounts.get(link.account_id)
        if account is None:
            continue
        spec = BROKERS.get(account.broker)
        out.append(
            LinkOut(
                account_id=link.account_id,
                label=account.label,
                broker=account.broker,
                broker_name=spec.spec.name if spec else account.broker,
                multiplier=link.multiplier,
                leverage=link.leverage,
                enabled=link.enabled,
                logged_in=session_active(account),
                open_lots=held.get(link.account_id, 0),
            )
        )
    kind = strategy_kind(links, strategies_read.brokers_of(accounts))
    return ControlsOut(
        strategy_id=strategy.id,
        mode=kind_mode(kind),
        kind=kind,
        running=strategies_read.is_running(strategy),
        entries_paused=bool(strategy.entries_paused),
        delta=is_delta(strategy.params or {}),
        accounts=out,
        note=note,
    )


def _as_in(links: list[StrategyAccount]) -> list[AccountIn]:
    return [
        AccountIn(account_id=x.account_id, multiplier=x.multiplier, leverage=x.leverage, enabled=x.enabled)
        for x in links
    ]


async def _validated(request: Request, db, strategy: Strategy, wanted: list[AccountIn]) -> list[AccountIn]:
    errors: dict[str, str] = {}
    known = set(await queries.account_ids(db))
    accounts = clean_accounts(wanted, known, errors)
    if errors:
        raise FieldErrors(errors)
    brokers = await strategies_read._broker_accounts(db)
    problem = account_error(
        strategy.params or {},
        [
            (brokers[i.account_id].label, brokers[i.account_id].broker)
            for i in accounts
            if i.account_id in brokers
        ],
    )
    if problem:
        raise FieldErrors({"accounts": problem})
    await strategies_validation._check_link_leverage(request, db, strategy, {}, accounts, errors)
    if errors:
        raise FieldErrors(errors)
    if strategies_read.is_running(strategy):
        enabled = [i for i in accounts if i.enabled]
        if not enabled:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "A running strategy needs at least one enabled account for new entries. "
                "Pause new entries or stop the strategy instead.",
            )
        for item in enabled:
            account = brokers[item.account_id]
            if not session_active(account):
                name = BROKERS[account.broker].spec.name if account.broker in BROKERS else account.broker
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"{account.label} isn't logged in. Log in to {name} before it takes new entries.",
                )
    return accounts


async def _changed(request: Request, db, strategy: Strategy, title: str, message: str) -> None:
    strategy.updated_at = utcnow()
    await post_update(db, level="info", category="strategies", title=title, message=message)
    await db.commit()
    await push_controls(strategies_read._redis(request), db, strategy.id)


async def stop_account_after_entry(
    redis, db, payload: dict[str, Any], *, defer: bool = False
) -> Callable[[], Awaitable[None]] | None:
    try:
        strategy_id = int(payload.get("strategy_id"))
        account_id = int(payload.get("account_id"))
    except (TypeError, ValueError):
        return None
    strategy = await queries.strategy_by_id(db, strategy_id)
    if strategy is None:
        return None
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    link = next((x for x in links if x.account_id == account_id), None)
    if link is not None:
        link.enabled = False
    paused = False
    if strategies_read.is_running(strategy) and not strategy.entries_paused and not any(x.enabled for x in links):
        strategy.entries_paused = True
        paused = True
    strategy.updated_at = utcnow()
    label = await _label(db, account_id)
    squareoff = bool(payload.get("squareoff"))
    parts = [
        str(payload.get("reason") or "Its entry failed.")[:400],
        f"{label} takes no new entries from this strategy until you turn it on again under Accounts.",
        "Its open legs in this strategy are exited at market."
        if squareoff
        else "Its open legs keep their stop-loss and target.",
    ]
    if paused:
        parts.append("It was the last account taking entries, so new entries are paused.")
    await post_update(
        db,
        level="error",
        category="strategies",
        title=f"{strategy.name}: {label} stopped{' and squared off' if squareoff else ''} after an entry failed",
        message=" ".join(parts),
        dedupe_key=f"account-stop:{payload.get('ref') or f'{strategy_id}:{account_id}'}",
        account_id=account_id,
    )
    if defer:
        await db.flush()
        return partial(push_controls, redis, db, strategy.id)
    await db.commit()
    await push_controls(redis, db, strategy.id)
    return None


def _when(strategy: Strategy) -> str:
    return NEXT_ENTRIES if strategies_read.is_running(strategy) else "From the next start."


def _times(value: int) -> str:
    return f"×{value}"


async def _label(db, account_id: int) -> str:
    account = await queries.account_by_id(db, account_id)
    return account.label if account else f"Account {account_id}"


async def read_controls(strategy_id: int, db: Db) -> ControlsOut:
    strategy = await strategies_read._strategy(db, strategy_id)
    out = await controls_out(db, strategy)
    await db.commit()
    return out


async def add_account(strategy_id: int, body: LinkIn, request: Request, db: Db) -> ControlsOut:
    strategy = await strategies_read._strategy(db, strategy_id)
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    if any(link.account_id == body.account_id for link in links):
        raise FieldErrors({"account_id": "This account is already linked; change its multiplier instead."})
    wanted = [*_as_in(links), AccountIn(**body.model_dump())]
    accounts = await _validated(request, db, strategy, wanted)
    await strategies_validation._save_accounts(db, strategy.id, accounts)
    label = await _label(db, body.account_id)
    when = _when(strategy)
    await _changed(
        request,
        db,
        strategy,
        f"{strategy.name}: {label} added {_times(body.multiplier)}",
        f"{when} Legs already open stay on the accounts that entered them.",
    )
    return await controls_out(db, strategy, f"{label} added. {when}")


async def edit_account(
    strategy_id: int, account_id: int, body: LinkPatch, request: Request, db: Db
) -> ControlsOut:
    strategy = await strategies_read._strategy(db, strategy_id)
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    wanted = _as_in(links)
    item = next((x for x in wanted if x.account_id == account_id), None)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This account isn't linked to the strategy.")
    before = (item.multiplier, item.enabled, item.leverage)
    if body.multiplier is not None:
        item.multiplier = body.multiplier
    if body.enabled is not None:
        item.enabled = body.enabled
    if "leverage" in body.model_fields_set:
        item.leverage = body.leverage
    accounts = await _validated(request, db, strategy, wanted)
    await strategies_validation._save_accounts(db, strategy.id, accounts)
    label = await _label(db, account_id)
    when = _when(strategy)
    parts = []
    if body.multiplier is not None and body.multiplier != before[0]:
        parts.append(f"multiplier {_times(before[0])} → {_times(body.multiplier)}")
    if body.enabled is not None and body.enabled != before[1]:
        parts.append("takes new entries again" if body.enabled else "takes no new entries")
    if "leverage" in body.model_fields_set and item.leverage != before[2]:
        parts.append(f"leverage {before[2] or 'default'} → {item.leverage or 'default'}")
    if parts:
        await _changed(request, db, strategy, f"{strategy.name}, {label}: {', '.join(parts)}", when)
    else:
        await db.commit()
    return await controls_out(db, strategy, f"{label}: {', '.join(parts) or 'no change'}. {when}")


async def remove_account(strategy_id: int, account_id: int, request: Request, db: Db) -> ControlsOut:
    strategy = await strategies_read._strategy(db, strategy_id)
    links = (await strategies_read._links(db, [strategy.id]))[strategy.id]
    if not any(link.account_id == account_id for link in links):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This account isn't linked to the strategy.")
    wanted = [x for x in _as_in(links) if x.account_id != account_id]
    if strategies_read.is_running(strategy) and not any(x.enabled for x in wanted):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This is the strategy's last account for new entries. Pause new entries or stop the strategy instead.",
        )
    accounts = await _validated(request, db, strategy, wanted) if wanted else []
    await strategies_validation._save_accounts(db, strategy.id, accounts)
    label = await _label(db, account_id)
    held = (await open_lots_by_account(db, strategy.id)).get(account_id, 0)
    note = (
        f"Its {held} open lot(s) stay managed by the leg handler until they close."
        if held
        else "It has no open legs in this strategy."
    )
    await _changed(request, db, strategy, f"{strategy.name}: {label} removed", f"{_when(strategy)} {note}")
    return await controls_out(db, strategy, f"{label} removed. {note}")


async def set_entries(strategy_id: int, body: EntriesIn, request: Request, db: Db) -> ControlsOut:
    strategy = await strategies_read._strategy(db, strategy_id)
    if bool(strategy.entries_paused) != body.paused:
        strategy.entries_paused = body.paused
        title = f"{strategy.name}: new entries {'paused' if body.paused else 'resumed'}"
        message = (
            "Open legs keep their stops, targets and exits; new entry signals are skipped."
            if body.paused
            else "The strategy takes new entries again."
        )
        await _changed(request, db, strategy, title, message)
    else:
        await db.commit()
    return await controls_out(
        db, strategy, "New entries are paused." if body.paused else "New entries are allowed."
    )


def _skip_reason(action: str, strategy: Strategy, legs: int) -> str | None:
    state = strategy.state or "stopped"
    active = state in strategies_read.ACTIVE_STATES or (strategy.desired_state == "running" and state != "crashed")
    can_stop = state != "stopping" and (active or strategy.desired_state == "running")
    if action == "start":
        return None if not active or state == "crashed" else f"Already started ({state})."
    if action == "stop":
        return None if can_stop else "Already stopping." if state == "stopping" else "Already stopped."
    if action == "stop_squareoff":
        if can_stop or legs > 0:
            return None
        return (
            "Already stopping, with no open legs."
            if state == "stopping"
            else "Already stopped, with no open legs."
        )
    if not active or state in ("stopping", "crashed"):
        return "Not running."
    if action == "pause" and strategy.entries_paused:
        return "Entries are already paused."
    if action == "resume" and not strategy.entries_paused:
        return "Entries aren't paused."
    return None


async def _bulk_one(action: str, strategy: Strategy, fresh: bool, request: Request, db) -> str:
    strategy_id, autorun = strategy.id, strategy.autorun is not False
    if action == "start":
        await strategies_runs.start_strategy(strategy_id, request, db, strategies_module.StartIn(fresh=fresh))
        return "Started." if autorun else "Started for its next session only (autorun is off)."
    if action in ("stop", "stop_squareoff"):
        squareoff = action == "stop_squareoff"
        await strategies_runs.stop_strategy(strategy_id, request, db, strategies_module.StopIn(squareoff=squareoff))
        return "Stop and square off sent." if squareoff else "Stop sent."
    reply = await set_entries(strategy_id, EntriesIn(paused=action == "pause"), request, db)
    return reply.note


async def bulk(body: BulkIn, request: Request, db: Db) -> BulkOut:
    ids = list(dict.fromkeys(body.strategy_ids))
    strategies = {row.id: row for row in await queries.strategies_by_ids(db, ids)}
    legs = dict((await queries.open_leg_counts(db, ids)).all())
    await db.commit()
    results: list[BulkResult] = []
    for strategy_id in ids:
        strategy = strategies.get(strategy_id)
        if strategy is None:
            results.append(
                BulkResult(strategy_id=strategy_id, name=None, outcome="failed", message="Not found.")
            )
            continue
        await db.refresh(strategy)
        name = strategy.name
        skip = _skip_reason(body.action, strategy, int(legs.get(str(strategy_id), 0)))
        if skip:
            results.append(BulkResult(strategy_id=strategy_id, name=name, outcome="skipped", message=skip))
            continue
        try:
            message = await _bulk_one(body.action, strategy, body.fresh, request, db)
        except HTTPException as exc:
            await db.rollback()
            results.append(
                BulkResult(strategy_id=strategy_id, name=name, outcome="failed", message=str(exc.detail))
            )
            continue
        except FieldErrors as exc:
            await db.rollback()
            text = "; ".join(f"{key}: {value}" for key, value in exc.fields.items())
            results.append(BulkResult(strategy_id=strategy_id, name=name, outcome="failed", message=text))
            continue
        results.append(BulkResult(strategy_id=strategy_id, name=name, outcome="done", message=message))
    counts = {
        outcome: sum(1 for item in results if item.outcome == outcome)
        for outcome in ("done", "skipped", "failed")
    }
    return BulkOut(action=body.action, results=results, **counts)


async def pause_all(request: Request, db, paused: bool) -> int:
    redis = strategies_read._redis(request)
    changed = 0
    running = list(await queries.running_strategies(db))
    for strategy in running:
        if bool(strategy.entries_paused) != paused:
            strategy.entries_paused = paused
            strategy.updated_at = utcnow()
            changed += 1
    if changed:
        await post_update(
            db,
            level="warning" if paused else "info",
            category="strategies",
            title=f"New entries {'paused' if paused else 'resumed'} for {changed} running strateg{'y' if changed == 1 else 'ies'}",
            message="Open legs keep their stops, targets and exits." if paused else "",
        )
    await db.commit()
    for strategy in running:
        await push_controls(redis, db, strategy.id)
    return changed


async def squareoff_strategy_account(strategy_id: int, account_id: int, request: Request, db: Db) -> dict:
    from ..monitor.exits import exit_legs

    strategy = await strategies_read._strategy(db, strategy_id)
    label = await _label(db, account_id)
    result = await exit_legs(request, db, account_id, strategy.id)
    await post_update(
        db,
        level="warning",
        category="orders",
        title=f"{strategy.name}: square off on {label}, {result['sent']} of {result['requested']} exit(s) sent",
        message="; ".join(f"{f['uid']}: {f['error']}" for f in result["failed"])[:900],
    )
    await db.commit()
    return result
