from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from fastapi import FastAPI
from nats.js.api import AckPolicy, ConsumerConfig
from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import (
    LEG_EVENTS_STREAM,
    LEGS_OPEN,
    STRATEGIES_DESIRED,
    STRATEGY_ASSIGNMENT,
    STRATEGY_EVENTS_STREAM,
    decode,
    encode,
    ensure_strategy_streams,
)
from core.scheduling.market_calendar import IST
from core.security import signing
from core.security.text import defang

from ...database import strategies as queries
from ...database.session import ReadSessionLocal, utcnow
from ...models import (
    ChildOrder,
    Leg,
    Order,
    Strategy,
    StrategyAccount,
)
from ...nats.strategies import assignment_changed, bind, drained
from ...nats.strategies_events import _consume
from ..accounts.account_limits import limit_rows, store_limit_event
from ..trading.orders_events import CHILD_FIELDS, PARENT_FIELDS
from ..updates import post_update
from .code_check import check
from .pnl import today
from .spec import run_payload
from .timings import keep_timing

log = logging.getLogger("volrix.strategies")

LEGS_CONSUMER = "backend-legs"
STRATEGIES_CONSUMER = "backend-strategies"
CATEGORY = "strategies"
KEEP_LOGS = 5000
LOG_LEVELS = ("info", "warning", "error", "print")
LOG_UPDATE_TITLES = {"symbol": "symbol not found", "data": "no candles today"}
LOG_UPDATE_COOLDOWN = 12 * 3600
MAX_LOG_UPDATES = 5
LIVE_STATES = ("running", "waiting")
ENDED_STATES = ("stopped", "crashed")
MAX_LOG_TEXT = 8000


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _leg_title(snapshot: dict[str, Any]) -> str:
    strategy = snapshot.get("strategy_name") or f"Strategy {snapshot.get('strategy_id')}"
    leg = snapshot.get("name") or snapshot.get("display") or snapshot.get("symbol") or snapshot.get("uid")
    return f"{strategy}: {leg}"


async def _account_label(db: AsyncSession, account_id: int | None) -> str:
    account = await queries.account_by_id(db, account_id) if account_id is not None else None
    return account.label if account else f"Account {account_id}"


async def leg_updates(
    db: AsyncSession, before: dict[str, Any] | None, after: dict[str, Any], message: str | None
) -> None:
    uid = after.get("uid")
    at = parse_time(after.get("updated_at"))
    if after.get("attention") and not (before or {}).get("attention"):
        await post_update(
            db,
            level="critical",
            category=CATEGORY,
            title=f"{_leg_title(after)} needs attention",
            message=message
            or "An exit was rejected or an account still holds quantity with nothing pending. "
            "Check it on the Positions page.",
            dedupe_key=f"leg:{uid}:attention",
            at=at,
        )
    earlier = {
        _int(item.get("account_id")): item.get("error")
        for item in (before or {}).get("accounts") or []
        if isinstance(item, dict)
    }
    for item in after.get("accounts") or []:
        if not isinstance(item, dict) or not item.get("error"):
            continue
        account_id = _int(item.get("account_id"))
        if item["error"] == earlier.get(account_id):
            continue
        label = await _account_label(db, account_id)
        await post_update(
            db,
            level="error",
            category=CATEGORY,
            title=f"{_leg_title(after)}: order rejected in {label}",
            message=str(item["error"]),
            account_id=account_id if account_id else None,
            dedupe_key=f"leg:{uid}:{account_id}:error",
            at=at,
        )


async def store_leg(db: AsyncSession, snapshot: dict[str, Any], message: str | None = None) -> Leg | None:
    uid = str(snapshot.get("uid") or "").strip()
    if not uid:
        raise ValueError("A leg snapshot without a uid")
    version = _int(snapshot.get("version")) or 0
    row = await queries.leg_by_uid(db, uid)
    if row is not None and version <= row.version:
        return None
    before = dict(row.snapshot) if row is not None and row.snapshot else None
    created = parse_time(snapshot.get("created_at")) or utcnow()
    if row is None:
        row = Leg(uid=uid, trade_date=created.astimezone(IST).date())
        queries.add_leg(db, row)
    row.strategy_id = str(snapshot.get("strategy_id") or "")
    row.run_id = snapshot.get("run_id")
    row.leg_id = str(snapshot.get("leg_id") or "")
    row.cycle = _int(snapshot.get("cycle")) or 1
    row.name = snapshot.get("name")
    row.instrument = str(snapshot.get("instrument") or "")
    row.symbol = snapshot.get("symbol")
    row.side = str(snapshot.get("side") or "")
    row.state = str(snapshot.get("state") or "")
    row.phase = str(snapshot.get("phase") or "")
    row.final = bool(snapshot.get("final"))
    row.attention = bool(snapshot.get("attention"))
    row.archived = bool(snapshot.get("archived"))
    row.mode = str(snapshot.get("mode") or "")
    row.version = version
    row.snapshot = snapshot
    row.updated_at = parse_time(snapshot.get("updated_at")) or utcnow()
    row.opened_at = parse_time(snapshot.get("entry_at"))
    row.closed_at = (parse_time(snapshot.get("exit_at")) or row.updated_at) if row.final else None
    await db.flush()
    await leg_updates(db, before, snapshot, message)
    return row


async def store_leg_event(
    db: AsyncSession, payload: dict[str, Any], redis=None, *, defer: bool = False, app: FastAPI | None = None
) -> Callable[[], Awaitable[None]] | None:
    if payload.get("type") == "account_limit":
        return await store_limit_event(db, payload, app)
    if payload.get("type") == "account_stop":
        from .strategy_controls import stop_account_after_entry

        return await stop_account_after_entry(redis, db, payload, defer=defer)
    snapshot = payload.get("leg")
    if not isinstance(snapshot, dict):
        return None
    message = payload.get("message")
    await store_leg(db, snapshot, message)
    uid = str(snapshot["uid"])
    kind = str(payload.get("kind") or "note")[:16]
    result = await queries.add_leg_event(
        db,
        uid=uid,
        strategy_key=str(snapshot.get("strategy_id") or ""),
        kind=kind,
        message=message,
        at=parse_time(payload.get("at")) or utcnow(),
        ref=f"{uid}:{_int(snapshot.get('version')) or 0}",
    )
    if result.rowcount and kind == "failed":
        await post_update(
            db,
            level="error",
            category=CATEGORY,
            title=f"{_leg_title(snapshot)}: entry failed",
            message=message or "No account got a fill.",
            dedupe_key=f"leg:{uid}:failed",
            at=parse_time(payload.get("at")),
        )
    return None


async def _status(
    db: AsyncSession, strategy_id: int, payload: dict[str, Any], redis=None, *, defer: bool = False
) -> Callable[[], Awaitable[None]] | None:
    run_id = str(payload.get("run_id") or "")
    state = str(payload.get("state") or "")[:16]
    if not run_id or not state:
        return None
    message = payload.get("message")
    at = parse_time(payload.get("at")) or utcnow()
    run = await queries.run_by_id(db, run_id)
    if run is not None and run.strategy_id == strategy_id:
        run.state = state
        run.message = message
        if state in ENDED_STATES:
            run.ended_at = run.ended_at or at
        elif state in LIVE_STATES or state == "starting":
            run.ended_at = None
    strategy = await queries.strategy_by_id(db, strategy_id)
    if strategy is None or strategy.run_id != run_id:
        return None
    timing = payload.get("timing")
    effect = partial(keep_timing, redis, strategy_id, timing) if timing is not None and defer else None
    if timing is not None and not defer:
        await keep_timing(redis, strategy_id, timing)
    previous = strategy.state
    strategy.state = state
    strategy.state_message = message
    if payload.get("last_candle"):
        strategy.last_candle = str(payload["last_candle"])[:40]
    if state in ENDED_STATES:
        strategy.stopped_at = at
    if state == "stopped" and payload.get("done") and strategy.desired_state == "running":
        strategy.desired_state = "stopped"
    if state in LIVE_STATES and previous not in LIVE_STATES:
        await post_update(
            db,
            level="info",
            category=CATEGORY,
            title=f"{strategy.name} started",
            message=message or "The strategy is running.",
            dedupe_key=f"strategy:{strategy_id}:{run_id}:started",
            at=at,
        )
    elif state == "stopped" and previous != "stopped":
        await post_update(
            db,
            level="info",
            category=CATEGORY,
            title=f"{strategy.name} stopped",
            message=message or "The strategy was stopped.",
            dedupe_key=f"strategy:{strategy_id}:{run_id}:stopped",
            at=at,
        )
    elif state == "crashed" and previous != "crashed":
        await post_update(
            db,
            level="critical",
            category=CATEGORY,
            title=f"{strategy.name} crashed",
            message=message or "The strategy process stopped unexpectedly. Its open legs stay protected.",
            dedupe_key=f"strategy:{strategy_id}:crashed",
            at=at,
        )
    return effect


async def trim_logs(db: AsyncSession, strategy_id: int, keep: int = KEEP_LOGS) -> None:
    cutoff = await queries.log_cutoff(db, strategy_id, keep)
    if cutoff is not None:
        await queries.delete_logs_up_to(db, strategy_id, cutoff)


def log_rows(strategy_id: int, run_id: Any, lines: Any) -> list[dict[str, Any]]:
    rows = []
    for line in lines if isinstance(lines, list) else []:
        if not isinstance(line, dict):
            continue
        level = str(line.get("level") or "info").lower()
        rows.append(
            {
                "strategy_id": strategy_id,
                "run_id": str(run_id)[:16] if run_id else None,
                "at": parse_time(line.get("at")) or utcnow(),
                "level": level if level in LOG_LEVELS else "info",
                "text": str(line.get("text") or "")[:MAX_LOG_TEXT],
            }
        )
    return rows[-KEEP_LOGS:]


async def log_updates(db: AsyncSession, strategy: Strategy, lines: Any) -> None:
    posted = 0
    for line in lines if isinstance(lines, list) else []:
        if posted >= MAX_LOG_UPDATES:
            return
        if not isinstance(line, dict):
            continue
        key = str(line.get("update") or "")[:120]
        title = LOG_UPDATE_TITLES.get(key.partition(":")[0])
        if title is None:
            continue
        await post_update(
            db,
            level="warning",
            category=CATEGORY,
            title=f"{strategy.name}: {title}",
            message=defang(line.get("text") or "", 4000),
            dedupe_key=f"strategy:{strategy.id}:{key}",
            cooldown=LOG_UPDATE_COOLDOWN,
            at=parse_time(line.get("at")),
        )
        posted += 1


async def _logs(db: AsyncSession, strategy_id: int, payload: dict[str, Any]) -> None:
    strategy = await queries.strategy_by_id(db, strategy_id)
    if strategy is None:
        return
    rows = log_rows(strategy_id, payload.get("run_id"), payload.get("lines"))
    if rows:
        await queries.add_logs(db, rows)
        await trim_logs(db, strategy_id)
        await log_updates(db, strategy, payload.get("lines"))


async def store_strategy_event(
    db: AsyncSession, payload: dict[str, Any], redis=None, *, defer: bool = False
) -> Callable[[], Awaitable[None]] | None:
    strategy_id = _int(payload.get("strategy_id"))
    if strategy_id is None:
        return None
    if payload.get("type") == "status":
        return await _status(db, strategy_id, payload, redis, defer=defer)
    if payload.get("type") == "log":
        await _logs(db, strategy_id, payload)
    return None


def parent_snapshot(parent: Order, children: list[ChildOrder]) -> dict[str, Any]:
    item = {name: getattr(parent, name) for name in ("intent_id", "account_id", *PARENT_FIELDS)}
    item["expiry"] = parent.expiry.isoformat() if parent.expiry else None
    item["created_at"] = parent.created_at.isoformat()
    item["updated_at"] = parent.updated_at.isoformat()
    item["children"] = [{name: getattr(c, name) for name in ("client_id", *CHILD_FIELDS)} for c in children]
    return item


def intent_ids(snapshots: list[dict[str, Any]]) -> list[str]:
    found = set()
    for snapshot in snapshots:
        for account in snapshot.get("accounts") or []:
            for order in (account.get("orders") or []) if isinstance(account, dict) else []:
                intent = str(order.get("intent_id") or "") if isinstance(order, dict) else ""
                if intent.startswith("lg."):
                    found.add(intent)
    return sorted(found)


async def stored_parents(db: AsyncSession, ids: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        parents = list(await queries.orders_of_intents(db, chunk))
        children: dict[str, list[ChildOrder]] = {}
        for child in await queries.children_of_intents(db, chunk):
            children.setdefault(child.intent_id, []).append(child)
        for parent in parents:
            out[parent.intent_id] = parent_snapshot(parent, children.get(parent.intent_id, []))
    return out


OPEN_PAGE_BYTES = 600_000


async def open_legs(subscription, after: int = 0) -> dict[str, Any]:
    if subscription is not None and after == 0:
        await drained(subscription)
    async with ReadSessionLocal() as db:
        rows = list(await queries.legs_to_recover(db, today()))
        page: list[dict[str, Any]] = []
        size = 0
        for row in rows[after:]:
            weight = len(encode(row.snapshot))
            if page and size + weight > OPEN_PAGE_BYTES:
                break
            page.append(row.snapshot)
            size += weight
        orders = await stored_parents(db, intent_ids(page))
        limits = await limit_rows(db) if after == 0 else None
    following = after + len(page)
    return {"ok": True, "legs": page, "orders": orders, "next": following if following < len(rows) else None, "limits": limits}


async def enabled_accounts(db: AsyncSession, strategy_id: int) -> list[StrategyAccount]:
    rows = await queries.links_of_strategy(db, strategy_id)
    return [row for row in rows if row.enabled]


async def desired_runs() -> dict[str, Any]:
    async with ReadSessionLocal() as db:
        strategies = list(await queries.strategies_to_run(db))
        brokers = dict((await queries.account_brokers(db)).tuples().all())
        runs = []
        for strategy in strategies:
            if not strategy.run_id:
                continue
            accounts = await enabled_accounts(db, strategy.id)
            class_name = check(strategy.code, strategy.class_name).class_name
            runs.append(
                run_payload(strategy, accounts, strategy.run_id, class_name, fresh=False, brokers=brokers)
            )
    return {"ok": True, "runs": runs}


def _config() -> ConsumerConfig:
    return ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, ack_wait=60, max_deliver=-1)


async def run(app: FastAPI) -> None:
    messaging = app.state.messaging
    bind(messaging)
    while not messaging.connected:  # noqa: ASYNC110
        await asyncio.sleep(0.5)
    nc = messaging.nc
    js = nc.jetstream()
    while True:
        try:
            await ensure_strategy_streams(js)
            legs = await messaging.pull_subscribe(
                js,
                "legs.event.>", durable=LEGS_CONSUMER, stream=LEG_EVENTS_STREAM, config=_config()
            )
            strategies = await messaging.pull_subscribe(
                js,
                "strategy.event.>",
                durable=STRATEGIES_CONSUMER,
                stream=STRATEGY_EVENTS_STREAM,
                config=_config(),
            )
            break
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("JetStream not ready for strategies; retrying", exc_info=True)
            await asyncio.sleep(3)
    app.state.leg_events = legs

    async def on_open(message) -> None:
        try:
            asked = decode(message.data) if message.data else {}
            reply = await open_legs(legs, max(int(asked.get("after") or 0), 0))
        except Exception as exc:
            log.exception("Couldn't list the open legs")
            reply = {"ok": False, "error": f"The backend couldn't list the legs ({type(exc).__name__})."}
        await message.respond(encode(reply))

    async def on_desired(message) -> None:
        try:
            reply = await desired_runs()
        except Exception as exc:
            log.exception("Couldn't list the strategies to run")
            reply = {
                "ok": False,
                "error": f"The backend couldn't list the strategies ({type(exc).__name__}).",
            }
        await message.respond(encode(reply))

    async def on_assignment(message) -> None:
        from .strategy_controls import assignment_reply

        try:
            reply = await assignment_reply(decode(message.data))
        except Exception as exc:
            log.exception("Couldn't list a strategy's accounts for the leg handler")
            reply = {"ok": False, "error": f"The backend couldn't list the accounts ({type(exc).__name__})."}
        await message.respond(encode(reply))

    await nc.subscribe(LEGS_OPEN, cb=signing.require(on_open))
    await nc.subscribe(STRATEGIES_DESIRED, cb=on_desired)
    await nc.subscribe(STRATEGY_ASSIGNMENT, cb=on_assignment)
    await assignment_changed()
    log.info("Storing leg and strategy events and answering the leg handler and the supervisor")
    await asyncio.gather(
        _consume(
            legs,
            lambda db, payload: store_leg_event(
                db, payload, getattr(app.state, "redis", None), defer=True, app=app
            ),
            "leg",
            signed=True,
        ),
        _consume(
            strategies,
            lambda db, payload: store_strategy_event(db, payload, getattr(app.state, "redis", None), defer=True),
            "strategy",
        ),
    )
