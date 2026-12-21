from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

JOBS_STREAM = "JOBS"
JOBS_SUBJECTS = ["jobs.>"]

INSTRUMENTS_REFRESH = "jobs.instruments.refresh"
AUTO_LOGIN = "jobs.accounts.auto_login"
UPDATES_CLEANUP = "jobs.updates.cleanup"
STREAM_UNIVERSES_REFRESH = "jobs.streams.universes"
CALENDAR_SYNC = "jobs.calendar.sync"

INSTRUMENTS_UPDATED = "events.instruments.updated"

DEFAULT_NATS_URL = "nats://nats:4222"


def nats_url() -> str | None:
    url = os.environ.get("NATS_URL", DEFAULT_NATS_URL).strip()
    return url or None


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), default=str).encode()


def decode(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def ensure_jobs_stream(js) -> None:
    from nats.js.api import DiscardPolicy, RetentionPolicy, StorageType, StreamConfig

    config = StreamConfig(
        name=JOBS_STREAM,
        subjects=JOBS_SUBJECTS,
        retention=RetentionPolicy.WORK_QUEUE,
        storage=StorageType.FILE,
        discard=DiscardPolicy.OLD,
        max_age=2 * 24 * 3600,
        max_msgs=10_000,
        duplicate_window=15 * 60,
    )
    try:
        await js.add_stream(config)
    except Exception:
        await js.update_stream(config)


ORDER_COMMANDS_STREAM = "ORDER_COMMANDS"
ORDER_EVENTS_STREAM = "ORDER_EVENTS"
ORDER_INTENT = "orders.cmd.intent.{account_id}"
ORDER_CANCEL = "orders.cmd.cancel.{account_id}"
ORDER_MODIFY = "orders.cmd.modify.{account_id}"
ORDER_EVENT = "orders.event.{account_id}"

ACCOUNT_ACCESS = "internal.accounts.access"
OPEN_ORDERS = "internal.orders.open"
ENGINE_BOOK = "internal.engine.book"
PAPER = "internal.paper.{op}"
ACCOUNTS_UPDATED = "events.accounts.updated"
LOGIN_SCHEDULES = "internal.accounts.schedules"
CALENDAR_SNAPSHOT = "internal.calendar.snapshot"
CALENDAR_EXPIRIES = "internal.calendar.expiries"
SCHEDULE_SETTINGS = "internal.settings.schedules"
SCHEDULER_STATUS = "internal.scheduler.status"
SYSTEM_PROCESS = "internal.system.process.{service}"
TELEMETRY_COLLECT = "internal.telemetry.collect"
CALENDAR_UPDATED = "events.calendar.updated"
SETTINGS_UPDATED = "events.settings.updated"

UPDATES_STREAM = "UPDATES"
UPDATES_NEW = "updates.new"


async def ensure_order_streams(js) -> None:
    from nats.js.api import DiscardPolicy, RetentionPolicy, StorageType, StreamConfig

    configs = [
        StreamConfig(
            name=ORDER_COMMANDS_STREAM,
            subjects=["orders.cmd.>"],
            retention=RetentionPolicy.WORK_QUEUE,
            storage=StorageType.FILE,
            discard=DiscardPolicy.OLD,
            max_age=24 * 3600,
            duplicate_window=2 * 3600,
        ),
        StreamConfig(
            name=ORDER_EVENTS_STREAM,
            subjects=["orders.event.>"],
            retention=RetentionPolicy.LIMITS,
            storage=StorageType.FILE,
            discard=DiscardPolicy.OLD,
            max_age=7 * 24 * 3600,
            duplicate_window=2 * 3600,
        ),
    ]
    for config in configs:
        try:
            await js.add_stream(config)
        except Exception:
            await js.update_stream(config)


async def ensure_updates_stream(js) -> None:
    from nats.js.api import DiscardPolicy, RetentionPolicy, StorageType, StreamConfig

    config = StreamConfig(
        name=UPDATES_STREAM,
        subjects=["updates.>"],
        retention=RetentionPolicy.WORK_QUEUE,
        storage=StorageType.FILE,
        discard=DiscardPolicy.OLD,
        max_age=7 * 24 * 3600,
        max_msgs=100_000,
        duplicate_window=15 * 60,
    )
    try:
        await js.add_stream(config)
    except Exception:
        await js.update_stream(config)


MD_TICK = "md.tick.{segment}"
MD_WATCH = "md.watch"
MD_BAR = "md.bar.{segment}"
MD_MINUTE_EXCHANGE = "md.minute.{exchange}"
MD_STATUS = "md.status"
MD_GREEKS = "md.greeks.{segment}"
MD_STRADDLE = "md.straddle.{segment}"
MD_GREEKS_DONE = "md.greeks.done.{exchange}"
GREEKS_STATUS = "internal.greeks.status"
STREAM_PLAN = "internal.streams.plan"
STREAM_STATUS = "internal.stream.status"
STREAM_CONTROL = "internal.stream.control"
STREAM_INSTRUMENTS = "internal.stream.instruments"
STREAM_WATCH = "internal.stream.watch"
MARKET_DATA_SETTINGS = "internal.settings.market_data"
POSITION_CHECK_SETTINGS = "internal.settings.position_check"
CANDLES_PERSIST = "jobs.candles.persist"

HISTORY_SYNC = "jobs.history.sync"
TRADES_BUILD = "jobs.trades.build"
HISTORY_INPUTS = "internal.history.inputs"
HISTORY_FINISHED = "internal.history.finished"
HISTORY_STATUS = "internal.history.status"
HISTORY_CONTROL = "internal.history.control"
HISTORY_CANDLES = "internal.history.candles"
HISTORY_CONTINUOUS = "internal.history.continuous"
HISTORY_DAILY = "internal.history.daily"
HISTORY_READ = "internal.history.read"
HISTORY_READ_PART = "internal.history.read.part"
HISTORY_DELETE = "internal.history.delete"
HISTORY_UPDATED = "events.history.updated"
HISTORY_BACKFILL = "jobs.history.backfill"
HISTORY_BACKFILL_FINISHED = "internal.history.backfill.finished"
HISTORY_BACKFILLED = "events.history.backfilled"
STREAMS_UPDATED = "events.streams.updated"

LEGS_RPC = "legs.rpc"
LEG_EVENTS_STREAM = "LEG_EVENTS"
LEG_EVENT = "legs.event.{strategy_id}"
LEGS_OPEN = "internal.legs.open"
LEGS_STATUS = "internal.legs.status"
LEGS_PRICES = "internal.legs.prices"

STRATEGY_RPC = "strategy.rpc"
STRATEGY_EVENTS_STREAM = "STRATEGY_EVENTS"
STRATEGY_EVENT = "strategy.event.{strategy_id}"
STRATEGIES_DESIRED = "internal.strategies.desired"
STRATEGY_ASSIGNMENT = "internal.strategies.assignment"
ASSIGNMENT_CHANGED = "events.strategies.assignment"


async def ensure_strategy_streams(js) -> None:
    from nats.js.api import DiscardPolicy, RetentionPolicy, StorageType, StreamConfig

    configs = [
        StreamConfig(
            name=LEG_EVENTS_STREAM,
            subjects=["legs.event.>"],
            retention=RetentionPolicy.LIMITS,
            storage=StorageType.FILE,
            discard=DiscardPolicy.OLD,
            max_age=7 * 24 * 3600,
            duplicate_window=2 * 3600,
        ),
        StreamConfig(
            name=STRATEGY_EVENTS_STREAM,
            subjects=["strategy.event.>"],
            retention=RetentionPolicy.LIMITS,
            storage=StorageType.FILE,
            discard=DiscardPolicy.OLD,
            max_age=2 * 24 * 3600,
            max_msgs=500_000,
            duplicate_window=15 * 60,
        ),
    ]
    for config in configs:
        try:
            await js.add_stream(config)
        except Exception:
            await js.update_stream(config)


DRAIN_WAIT = 0.05


def pending_after(messages: list) -> int:
    if not messages:
        return 0
    try:
        return max(int(messages[-1].metadata.num_pending), 0)
    except (AttributeError, TypeError, ValueError):
        return 0


async def fetch_ready(subscription, batch: int, wait: float, *, pending: int = 0) -> list:
    import nats.errors

    if pending <= 0:
        return await subscription.fetch(1, timeout=wait)
    try:
        return await subscription.fetch(min(pending, batch), timeout=DRAIN_WAIT)
    except nats.errors.TimeoutError:
        return []
