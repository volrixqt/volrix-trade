from __future__ import annotations

import secrets
import uuid
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from core.messaging.messaging import LEGS_RPC, STRATEGY_RPC

from ...database import strategies as queries
from ...database.session import Db, utcnow
from ...models import Strategy, StrategyRun
from ...nats.strategies import _ask, _needs_changed, assignment_changed
from ...schemas.strategies import StartIn, StopIn, StrategyOut
from ..accounts.accounts_sessions import session_active
from .code_check import check
from .spec import account_error, code_sha, normal_execution, product_error, run_payload
from .strategies_legs import LEGS_TIMEOUT
from .strategies_read import (
    ACTIVE_STATES,
    _broker_accounts,
    _links,
    _redis,
    _strategy,
    brokers_of,
    is_running,
    strategy_out,
)

START_TIMEOUT = 5.0
STOP_TIMEOUT = 15.0
SUPERVISOR_DOWN = "The strategy service isn't running."


async def _start_payload(db: AsyncSession, strategy: Strategy, run_id: str, fresh: bool) -> dict[str, Any]:
    result = check(strategy.code, strategy.class_name)
    if not result.ok:
        reason = result.errors[0] if result.errors else "The code doesn't pass the check."
        raise HTTPException(status.HTTP_409_CONFLICT, f"The code doesn't pass the check: {reason}")
    links = (await _links(db, [strategy.id]))[strategy.id]
    enabled = [link for link in links if link.enabled]
    problem = product_error(strategy.params or {}, normal_execution(strategy.execution))
    if problem:
        raise HTTPException(status.HTTP_409_CONFLICT, problem)
    if not enabled:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Link an account first: the Paper account to trade on paper, or a broker account to trade live.",
        )
    accounts = await _broker_accounts(db)
    problem = account_error(
        strategy.params or {},
        [
            (accounts[link.account_id].label, accounts[link.account_id].broker)
            for link in enabled
            if link.account_id in accounts
        ],
    )
    if problem:
        raise HTTPException(status.HTTP_409_CONFLICT, problem)
    for link in enabled:
        account = accounts.get(link.account_id)
        if account is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "One of the accounts no longer exists.")
        if not session_active(account):
            name = BROKERS[account.broker].spec.name if account.broker in BROKERS else account.broker
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{account.label} isn't logged in. Log in to {name} first."
            )
    return run_payload(
        strategy, enabled, run_id, result.class_name, fresh=fresh, brokers=brokers_of(accounts)
    )


async def _close_run(db: AsyncSession, run_id: str | None, state: str, message: str | None) -> None:
    if not run_id:
        return
    run = await queries.run_by_id(db, run_id)
    if run is not None and run.ended_at is None:
        run.ended_at = utcnow()
        if run.state in ACTIVE_STATES or run.state == "finished":
            run.state = state
            run.message = message


async def _start(request: Request, db: AsyncSession, strategy: Strategy, fresh: bool) -> None:
    run_id = secrets.token_hex(6)
    payload = await _start_payload(db, strategy, run_id, fresh)
    fields = ("desired_state", "run_id", "state", "state_message", "started_at", "stopped_at", "last_candle")
    previous = {name: getattr(strategy, name) for name in fields}
    now = utcnow()
    strategy.desired_state = "running"
    strategy.run_id = run_id
    strategy.state = "starting"
    strategy.state_message = None
    strategy.started_at = now
    strategy.stopped_at = None
    strategy.last_candle = None
    queries.add_run(
        db,
        StrategyRun(
            run_id=run_id,
            strategy_id=strategy.id,
            mode=payload["execution"]["mode"],
            state="starting",
            message=None,
            started_at=now,
            ended_at=None,
            code_sha=code_sha(strategy.code),
        ),
    )
    await db.commit()
    from .strategy_controls import mirror_controls

    await mirror_controls(_redis(request), db, strategy)
    await db.commit()
    reply = await _ask(request, STRATEGY_RPC, {"op": "start", "run": payload}, START_TIMEOUT)
    if reply is None or not reply.get("ok"):
        for name, value in previous.items():
            setattr(strategy, name, value)
        await queries.delete_run(db, run_id)
        await db.commit()
        if reply is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, SUPERVISOR_DOWN)
        raise HTTPException(
            status.HTTP_409_CONFLICT, str(reply.get("error") or "The strategy service refused to start it.")
        )
    await _close_run(db, previous["run_id"], "stopped", "Replaced by a new run.")
    await db.commit()
    await _needs_changed(request)


async def start_strategy(
    strategy_id: int, request: Request, db: Db, body: StartIn | None = None
) -> StrategyOut:
    strategy = await _strategy(db, strategy_id)
    await _start(request, db, strategy, (body or StartIn()).fresh)
    return await strategy_out(request, db, strategy)


async def stop_strategy(
    strategy_id: int, request: Request, db: Db, body: StopIn | None = None
) -> StrategyOut:
    strategy = await _strategy(db, strategy_id)
    squareoff = (body or StopIn()).squareoff
    strategy.desired_state = "stopped"
    await db.commit()
    await assignment_changed(strategy.id)
    reply = await _ask(
        request,
        STRATEGY_RPC,
        {"op": "stop", "strategy_id": str(strategy.id), "squareoff": squareoff},
        STOP_TIMEOUT,
    )
    if reply is None:
        if strategy.state in ACTIVE_STATES or strategy.state == "finished":
            strategy.state = "stopped"
            strategy.state_message = "Stopped while the strategy service wasn't running."
            strategy.stopped_at = utcnow()
        await _close_run(db, strategy.run_id, "stopped", "Stopped while the strategy service wasn't running.")
        await db.commit()
        if squareoff:
            await _ask(
                request,
                LEGS_RPC,
                {
                    "op": "squareoff",
                    "cmd_id": uuid.uuid4().hex,
                    "strategy_id": str(strategy.id),
                    "remark": "Squared off on stop.",
                    "reason": "squareoff",
                },
                LEGS_TIMEOUT,
            )
    elif not reply.get("ok"):
        raise HTTPException(
            status.HTTP_409_CONFLICT, str(reply.get("error") or "The strategy service refused to stop it.")
        )
    else:
        await queries.mark_stopping(db, strategy.id)
        await db.commit()
        await db.refresh(strategy)
        await _settle_stopping(db, strategy)
    await _needs_changed(request)
    return await strategy_out(request, db, strategy)


async def _settle_stopping(db: AsyncSession, strategy: Strategy) -> None:
    if strategy.state != "stopping" or not strategy.run_id:
        return
    run = await queries.run_by_id(db, strategy.run_id)
    if run is None or run.ended_at is None or run.state not in ("stopped", "crashed"):
        return
    strategy.state = run.state
    strategy.state_message = run.message
    strategy.stopped_at = strategy.stopped_at or run.ended_at
    await db.commit()


async def restart_strategy(
    strategy_id: int, request: Request, db: Db, body: StartIn | None = None
) -> StrategyOut:
    strategy = await _strategy(db, strategy_id)
    await _start_payload(db, strategy, "", False)
    if is_running(strategy):
        await db.commit()
        reply = await _ask(
            request,
            STRATEGY_RPC,
            {"op": "stop", "strategy_id": str(strategy.id), "squareoff": False},
            STOP_TIMEOUT,
        )
        if reply is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, SUPERVISOR_DOWN)
        if not reply.get("ok"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                str(reply.get("error") or "The strategy service refused to stop it."),
            )
    await _start(request, db, strategy, (body or StartIn()).fresh)
    return await strategy_out(request, db, strategy)
