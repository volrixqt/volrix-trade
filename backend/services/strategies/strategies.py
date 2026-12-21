from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import LEGS_RPC, LEGS_STATUS, STRATEGY_RPC

from ...database import strategies as queries
from ...database import strategy_state
from ...database.session import Db, utcnow
from ...models import Strategy
from ...nats.strategies import _ask
from ...schemas.strategies import CheckIn, MinuteTiming, RunOut, StrategyDetail, StrategyIn, StrategyOut
from . import code_check, mtm, pnl, strategies_legs
from .strategies_read import (
    _broker_accounts,
    _links,
    _redis,
    _strategy,
    is_running,
    strategy_detail,
    strategy_out,
    strategy_outs,
)
from .strategies_validation import _same_accounts, _save_accounts, _validate
from .timings import recent_timings

log = logging.getLogger("volrix.strategies")

SERVICE_TIMEOUT = 1.5
LOCKED = "Stop the strategy before changing its code, parameters, execution or accounts."


async def list_strategies(request: Request, db: Db) -> list[StrategyOut]:
    strategies = list(await queries.all_strategies(db))
    return await strategy_outs(request, db, strategies)


async def add_strategy(db: AsyncSession, body: StrategyIn, request: Request) -> Strategy:
    values, accounts = await _validate(db, body, None, request)
    now = utcnow()
    strategy = Strategy(
        **values,
        desired_state="stopped",
        state="stopped",
        created_at=now,
        updated_at=now,
    )
    queries.add_strategy_row(db, strategy)
    await db.flush()
    await _save_accounts(db, strategy.id, accounts or [])
    await _forget_saved_state(_redis(request), strategy.id)
    return strategy


async def create_strategy(body: StrategyIn, request: Request, db: Db) -> StrategyOut:
    strategy = await add_strategy(db, body, request)
    await db.commit()
    return await strategy_out(request, db, strategy)


async def check_code(body: CheckIn) -> dict[str, Any]:
    class_name = (body.class_name or "").strip() or None
    return await code_check.report_in_thread(body.code, class_name)


async def services(request: Request) -> dict[str, Any]:
    strategy_ping, strategy_status, legs_ping, legs_status = await asyncio.gather(
        _ask(request, STRATEGY_RPC, {"op": "ping"}, SERVICE_TIMEOUT),
        _ask(request, STRATEGY_RPC, {"op": "status"}, SERVICE_TIMEOUT),
        _ask(request, LEGS_RPC, {"op": "ping", "cmd_id": uuid.uuid4().hex}, SERVICE_TIMEOUT),
        _ask(request, LEGS_STATUS, {}, SERVICE_TIMEOUT),
    )
    status_ok = bool(strategy_status and strategy_status.get("ok"))
    runs = strategy_status.get("runs") if status_ok else None
    legs_info = legs_status if legs_status and legs_status.get("ok") else {}
    ping = legs_ping if legs_ping and legs_ping.get("ok") else {}
    return {
        "strategy": {
            "reachable": bool(strategy_ping and strategy_ping.get("ok")) or status_ok,
            "runs": runs if isinstance(runs, list) else [],
        },
        "legs": {
            "reachable": bool(ping) or bool(legs_info),
            "legs": legs_info.get("legs", ping.get("legs")),
            "open": legs_info.get("open", ping.get("open")),
            "attention": legs_info.get("attention"),
            "last_tick_ms": legs_info.get("last_tick_ms"),
        },
    }


async def _pnl_out(
    db: AsyncSession, strategy_ids: list[int] | None, day: date, account_id: int | None
) -> dict:
    found = await mtm.series(db, strategy_ids, day, account_id)
    names = pnl.account_names((await _broker_accounts(db)).values())
    ids = {row["strategy_id"] for row in found}
    titles = dict((await queries.strategy_names(db, ids)).all())
    await db.commit()
    for row in found:
        label, broker = names.get(row["account_id"], (f"Account {row['account_id']}", None))
        row.update(label=label, broker=broker, strategy_name=titles.get(row["strategy_id"]))
    return {"date": day.isoformat(), "series": found}


async def all_pnl(
    db: Db,
    day: Annotated[date | None, Query(alias="date")] = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    return await _pnl_out(db, None, day or pnl.today(), account_id)


async def strategy_pnl(
    strategy_id: int,
    db: Db,
    day: Annotated[date | None, Query(alias="date")] = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    await _strategy(db, strategy_id)
    out = await _pnl_out(db, [strategy_id], day or pnl.today(), account_id)
    return {"strategy_id": strategy_id, **out}


async def read_strategy(
    strategy_id: int, request: Request, db: Db, timings: Annotated[int, Query(ge=0, le=120)] = 0
) -> StrategyDetail:
    detail = await strategy_detail(request, db, await _strategy(db, strategy_id))
    if timings:
        rows = await recent_timings(_redis(request), strategy_id, timings)
        detail.timings = [MinuteTiming(**row) for row in rows]
    return detail


async def update_strategy(strategy_id: int, body: StrategyIn, request: Request, db: Db) -> StrategyDetail:
    strategy = await _strategy(db, strategy_id)
    values, accounts = await _validate(db, body, strategy, request)
    stored_accounts = (await _links(db, [strategy.id]))[strategy.id]
    if is_running(strategy):
        locked = ("code", "class_name", "params", "execution")
        if any(name in values and values[name] != getattr(strategy, name) for name in locked) or (
            accounts is not None and not _same_accounts(stored_accounts, accounts)
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, LOCKED)
    changed = False
    for name, value in values.items():
        if value != getattr(strategy, name):
            setattr(strategy, name, value)
            changed = True
    if accounts is not None and not _same_accounts(stored_accounts, accounts):
        await _save_accounts(db, strategy.id, accounts)
        changed = True
    if changed:
        strategy.updated_at = utcnow()
    await db.commit()
    if changed:
        from .strategy_controls import mirror_controls

        await mirror_controls(_redis(request), db, strategy)
        await db.commit()
    return await strategy_detail(request, db, strategy)


async def delete_strategy(strategy_id: int, request: Request, db: Db) -> Response:
    strategy = await _strategy(db, strategy_id)
    if is_running(strategy):
        raise HTTPException(status.HTTP_409_CONFLICT, "Stop the strategy before deleting it.")
    key = str(strategy.id)
    unfinished = await queries.unfinished_leg_count(db, key)
    if unfinished:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This strategy still has legs that aren't closed. Square them off first.",
        )
    await _forget_run(request, key)
    await strategies_legs.forget_legs(request, key)
    await queries.delete_leg_events(db, key)
    await queries.delete_legs(db, key)
    await queries.delete_logs(db, strategy.id)
    await queries.delete_runs(db, strategy.id)
    await queries.delete_links(db, strategy.id)
    await queries.delete_strategy_row(db, strategy)
    await db.commit()
    from .strategy_controls import forget_controls

    await forget_controls(_redis(request), strategy_id)
    await _forget_saved_state(_redis(request), strategy_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _forget_run(request: Request, key: str) -> None:
    reply = await _ask(request, STRATEGY_RPC, {"op": "forget", "strategy_id": key}, SERVICE_TIMEOUT)
    if reply is not None and not reply.get("ok"):
        raise HTTPException(
            status.HTTP_409_CONFLICT, str(reply.get("error") or "The strategy service refused to forget it.")
        )


async def _forget_saved_state(redis, strategy_id: int) -> None:
    if redis is None:
        return
    try:
        await strategy_state.delete_strategy_keys(redis, strategy_id)
    except Exception as exc:
        log.warning(
            "Couldn't delete strategy %s's saved state in Redis (%s)", strategy_id, type(exc).__name__
        )


async def list_runs(strategy_id: int, db: Db) -> list[RunOut]:
    await _strategy(db, strategy_id)
    rows = await queries.latest_runs(db, strategy_id)
    return [RunOut.model_validate(row, from_attributes=True) for row in rows]


async def read_logs(
    strategy_id: int,
    db: Db,
    after_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    before_id: int | None = None,
) -> dict[str, Any]:
    await _strategy(db, strategy_id)
    if after_id is not None:
        rows = list(await queries.logs_after(db, strategy_id, after_id, limit))
    else:
        rows = list(await queries.latest_logs(db, strategy_id, limit, before_id))
        rows.reverse()
    lines = [
        {"id": row.id, "at": row.at, "level": row.level, "text": row.text, "run_id": row.run_id}
        for row in rows
    ]
    return {"lines": lines, "last_id": rows[-1].id if rows else after_id}
