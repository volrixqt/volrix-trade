from __future__ import annotations

import asyncio
import math
import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import LEGS_RPC

from ...database import strategies as queries
from ...database.session import Db
from ...exceptions.errors import FieldErrors
from ...models import Leg
from ...nats.strategies import _ask
from ...schemas.strategies import ExitIn, FlatIn, ModifyIn, PartialExitIn, RiskIn
from ..trading.orders import order_out
from . import pnl
from .store import intent_ids, store_leg
from .strategies_read import _broker_accounts, _strategy, leg_marks

LEGS_TIMEOUT = 3.0
LEGS_DOWN = "The leg handler isn't running."


async def legs_call(request: Request, op: str, **fields: Any) -> dict[str, Any]:
    reply = await _ask(request, LEGS_RPC, {"op": op, "cmd_id": uuid.uuid4().hex, **fields}, LEGS_TIMEOUT)
    if reply is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, LEGS_DOWN)
    if not reply.get("ok"):
        raise HTTPException(status.HTTP_409_CONFLICT, str(reply.get("error") or "The leg handler refused."))
    return reply


async def forget_legs(request: Request, strategy_key: str) -> dict[str, Any]:
    return await legs_call(request, "forget", strategy_id=strategy_key)


async def leg_outs(
    request: Request, db: AsyncSession, snapshots: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    accounts = await _broker_accounts(db)
    strategy_ids = {int(s["strategy_id"]) for s in snapshots if str(s.get("strategy_id") or "").isdigit()}
    states: dict[str, str] = {}
    if strategy_ids:
        for sid, state in await queries.strategy_states(db, strategy_ids):
            states[str(sid)] = state
    await db.commit()
    marks, live = await leg_marks(request, snapshots)
    names = pnl.account_names(accounts.values())
    return [
        pnl.leg_out(
            s,
            marks.get(str(s.get("instrument") or "")),
            names,
            states.get(str(s.get("strategy_id"))),
            str(s.get("instrument") or "") in live,
        )
        for s in snapshots
    ]


async def _store_snapshots(db: AsyncSession, snapshots: list[Any]) -> list[dict[str, Any]]:
    stored = []
    for snapshot in snapshots:
        if isinstance(snapshot, dict) and snapshot.get("uid"):
            await store_leg(db, snapshot)
            stored.append(snapshot)
    await db.commit()
    return stored


async def legs_many(
    request: Request, calls: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any] | Exception]:
    async def one(op: str, fields: dict[str, Any]) -> dict[str, Any]:
        reply = await legs_call(request, op, **fields)
        if reply.get("refused"):
            raise HTTPException(status.HTTP_409_CONFLICT, str(reply["refused"]))
        return reply

    found = await asyncio.gather(*(one(op, fields) for op, fields in calls), return_exceptions=True)
    for item in found:
        if isinstance(item, BaseException) and not isinstance(item, Exception):
            raise item
    return list(found)


def reply_snapshots(replies: list[Any]) -> list[dict[str, Any]]:
    snapshots: dict[str, dict[str, Any]] = {}
    for reply in replies:
        if not isinstance(reply, dict):
            continue
        for snapshot in [reply.get("leg"), *(reply.get("legs") or [])]:
            if not isinstance(snapshot, dict) or not snapshot.get("uid"):
                continue
            uid = str(snapshot["uid"])
            held = snapshots.get(uid)
            if held is None or int(snapshot.get("version") or 0) >= int(held.get("version") or 0):
                snapshots[uid] = snapshot
    return list(snapshots.values())


async def store_replies(db: AsyncSession, replies: list[Any]) -> list[dict[str, Any]]:
    return await _store_snapshots(db, reply_snapshots(replies))


def failure_text(error: Exception) -> str:
    if isinstance(error, HTTPException):
        return str(error.detail)
    return f"The leg handler call failed ({type(error).__name__})."


async def squareoff_strategy(strategy_id: int, request: Request, db: Db) -> dict[str, Any]:
    strategy = await _strategy(db, strategy_id)
    await db.commit()
    reply = await legs_call(
        request,
        "squareoff",
        strategy_id=str(strategy.id),
        remark="Squared off from the app.",
        reason="squareoff",
    )
    stored = await _store_snapshots(db, reply.get("legs") or [])
    return {"legs": await leg_outs(request, db, stored)}


async def list_legs(
    request: Request,
    db: Db,
    strategy_id: str | None = None,
    status_: Annotated[Literal["open", "closed", "all"], Query(alias="status")] = "all",
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: int = Query(500, ge=1, le=2000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    on = day or pnl.today()
    rows = list(await queries.listed_legs(db, strategy_id, status_, on, pnl.today(), limit, offset))
    legs = await leg_outs(request, db, [row.snapshot for row in rows])
    return {"legs": legs, "summary": pnl.summary(legs)}


async def _leg(db: AsyncSession, uid: str) -> Leg:
    row = await queries.leg_by_uid(db, uid)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This leg doesn't exist.")
    return row


async def read_leg(uid: str, request: Request, db: Db) -> dict[str, Any]:
    row = await _leg(db, uid)
    events = await queries.events_of_leg(db, uid)
    event_list = [{"kind": e.kind, "message": e.message, "at": e.at} for e in events]
    ids = intent_ids([row.snapshot])
    orders = []
    if ids:
        parents = list(await queries.orders_of_intents_by_time(db, ids))
        counts: dict[str, int] = {}
        for intent in await queries.child_intents(db, ids):
            counts[intent] = counts.get(intent, 0) + 1
        labels = {a.id: a.label for a in await queries.broker_accounts(db)}
        orders = [order_out(p, labels.get(p.account_id), counts.get(p.intent_id, 0)) for p in parents]
    leg = (await leg_outs(request, db, [row.snapshot]))[0]
    return {**leg, "events": event_list, "orders": orders}


async def _leg_action(request: Request, db: AsyncSession, uid: str, op: str, **fields: Any) -> dict[str, Any]:
    await _leg(db, uid)
    await db.commit()
    reply = await legs_call(request, op, uid=uid, **fields)
    if reply.get("refused"):
        raise HTTPException(status.HTTP_409_CONFLICT, str(reply["refused"]))
    snapshot = reply.get("leg")
    if not isinstance(snapshot, dict) or not snapshot.get("uid"):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The leg handler answered without the leg.")
    await _store_snapshots(db, [snapshot])
    return (await leg_outs(request, db, [snapshot]))[0]


def _remark(value: str | None) -> dict[str, str]:
    text = (value or "").strip()
    return {"remark": text[:200]} if text else {}


async def exit_leg(uid: str, request: Request, db: Db, body: ExitIn | None = None) -> dict[str, Any]:
    fields = _remark((body or ExitIn()).remark)
    return await _leg_action(request, db, uid, "exit", reason="manual", **fields)


async def partial_exit_leg(uid: str, body: PartialExitIn, request: Request, db: Db) -> dict[str, Any]:
    if body.lots < 1:
        raise FieldErrors({"lots": "Exit at least 1 lot."})
    return await _leg_action(
        request, db, uid, "partial_exit", lots=body.lots, reason="manual", **_remark(body.remark)
    )


async def modify_leg(uid: str, body: ModifyIn, request: Request, db: Db) -> dict[str, Any]:
    if not math.isfinite(body.value) or body.value < 0:
        raise FieldErrors({"value": "Enter a level of 0 or more."})
    if body.index < 0:
        raise FieldErrors({"index": "Use a rule number of 0 or more."})
    return await _leg_action(
        request,
        db,
        uid,
        "modify",
        what=body.what,
        value=body.value,
        index=body.index,
        reset_trail=True,
        trail_from="price",
        force=body.force,
    )


async def set_leg_risk(uid: str, body: RiskIn, request: Request, db: Db) -> dict[str, Any]:
    fields = {
        name: getattr(body, name) for name in ("sl", "target", "trail") if getattr(body, name) is not None
    }
    if not fields:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Change the stop-loss, the target or the trailing."
        )
    return await _leg_action(request, db, uid, "set_risk", **fields)


async def _needs_running_strategy(db: AsyncSession, uid: str, what: str) -> None:
    row = await _leg(db, uid)
    key = str(row.strategy_id)
    strategy = await queries.strategy_by_id(db, int(key)) if key.isdigit() else None
    if strategy is None or strategy.state != "running":
        name = strategy.name if strategy is not None else "The strategy"
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{name} isn't running, so {what}. Start the strategy first."
        )


async def reenter_leg(uid: str, request: Request, db: Db) -> dict[str, Any]:
    await _needs_running_strategy(db, uid, "its legs can't be re-entered")
    return await _leg_action(request, db, uid, "reenter")


async def stop_leg_reentry(uid: str, request: Request, db: Db) -> dict[str, Any]:
    return await _leg_action(request, db, uid, "stop_reentry", freeze_wait=True, cancel_wait=True)


async def exit_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await _leg_action(request, db, uid, "account_exit", account_id=account_id)


async def stop_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    return await _leg_action(request, db, uid, "account_stop", account_id=account_id)


async def retry_leg_account(uid: str, account_id: int, request: Request, db: Db) -> dict[str, Any]:
    await _needs_running_strategy(db, uid, "an entry can't be retried")
    return await _leg_action(request, db, uid, "account_retry", account_id=account_id)


async def flat_leg_account(
    uid: str, account_id: int, request: Request, db: Db, body: FlatIn | None = None
) -> dict[str, Any]:
    price = (body or FlatIn()).price
    if price is not None and (not math.isfinite(price) or price <= 0):
        raise FieldErrors({"price": "Enter a price above 0, or leave it empty."})
    fields = {"price": price} if price is not None else {}
    return await _leg_action(request, db, uid, "account_flat", account_id=account_id, **fields)
