from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import TELEMETRY_COLLECT, encode
from core.telemetry import wire
from core.telemetry.counters import HOUR, RECORDER, Hour, Recorder, hour_of

from ...config.settings import settings
from ...database import telemetry as queries
from ...database.session import ReadSessionLocal, SessionLocal
from ...database.updates import load_setting, save_setting
from .report import app_version, body, build
from .sender import INVALID, SENT, Outbox, Outcome, endpoint, http_post

log = logging.getLogger("volrix.telemetry")

SETTINGS_KEY = "telemetry"
OUTBOX_KEY = "telemetry_outbox"
TICK = 60.0
GRACE = 120
DOCS_URL = "https://github.com/volrixqt/volrix-trade/blob/main/docs/telemetry.md"

Collect = Callable[[Any, bool, int], Awaitable[list[dict[str, Any]]]]
Post = Callable[[str, str], Awaitable[Outcome]]


async def accounts_per_broker(db: AsyncSession) -> dict[str, int]:
    return dict(Counter(await queries.account_brokers(db)))


class Telemetry:
    def __init__(
        self,
        app: Any,
        *,
        recorder: Recorder = RECORDER,
        post: Post | None = None,
        collect: Collect | None = None,
        clock: Callable[[], float] = time.time,
        url: str | None = None,
        sessions: Callable[[], Any] = SessionLocal,
        reads: Callable[[], Any] | None = None,
    ) -> None:
        self.app = app
        self.recorder = recorder
        self.post = post or http_post
        self.collector = collect or wire.collect
        self.clock = clock
        self.url = url or endpoint(settings.volrix_api_internal_url or settings.volrix_api_url)
        self.sessions = sessions
        self.reads = reads or (ReadSessionLocal if sessions is SessionLocal else sessions)
        self.hours: dict[int, Hour] = {}
        self.outbox: Outbox | None = None
        self.last_built: int | None = None
        self.started = hour_of(clock())
        self.lock = asyncio.Lock()
        self.generation = 0
        self.sending: asyncio.Task | None = None
        self.warned_invalid = False

    @property
    def nc(self) -> Any:
        messaging = getattr(getattr(self.app, "state", None), "messaging", None)
        return getattr(messaging, "nc", None)

    def on(self, config: dict[str, Any]) -> bool:
        return config.get("enabled") is True and config.get("opt_in") is True

    async def _load(self, db: AsyncSession) -> tuple[dict[str, Any], Outbox]:
        config = await load_setting(db, SETTINGS_KEY)
        if self.outbox is None:
            stored = await load_setting(db, OUTBOX_KEY)
            if self.outbox is None:
                self.outbox = Outbox.from_dict(stored)
                built = stored.get("last_built")
                self.last_built = built if isinstance(built, int) else None
        return config, self.outbox

    async def _save_outbox(self, db: AsyncSession) -> None:
        if self.outbox is not None:
            await save_setting(db, OUTBOX_KEY, {**self.outbox.to_dict(), "last_built": self.last_built})

    def _forget(self) -> None:
        self.generation += 1
        self.hours.clear()
        self.recorder.clear()
        if self.sending is not None and not self.sending.done():
            self.sending.cancel()

    async def _broadcast(self, enabled: bool) -> None:
        nc = self.nc
        if nc is None or not nc.is_connected:
            return
        try:
            await nc.publish(TELEMETRY_COLLECT, encode({"enabled": enabled}))
        except Exception:
            pass

    def _merge(self, parts: list[dict[str, Any]]) -> None:
        for part in parts:
            for item in part.get("hours") or []:
                start = item.get("start") if isinstance(item, dict) else None
                if not isinstance(start, int) or start % HOUR:
                    continue
                if self.last_built is not None and start <= self.last_built:
                    continue
                self.hours.setdefault(start, Hour()).add(item)

    async def tick(self) -> None:
        now = self.clock()
        current = hour_of(now)
        async with self.lock:
            async with self.reads() as db:
                config, outbox = await self._load(db)
            enabled = self.on(config)
            self.recorder.set_enabled(enabled)
            if not enabled:
                self._forget()
                if outbox.pending or self.last_built is not None:
                    async with self.sessions() as db:
                        outbox.clear()
                        self.last_built = None
                        await self._save_outbox(db)
                        await db.commit()
                await self._broadcast(False)
                return
            replies = await self.collector(self.nc, True, current)
            self._merge([{"hours": self.recorder.take(current)}, *replies])
            async with self.reads() as db:
                config, outbox = await self._load(db)
            if not self.on(config):
                return
            instance_id = config.get("instance_id")
            missing_id = not isinstance(instance_id, str) or not instance_id
            next_start = max((self.last_built + HOUR) if self.last_built is not None else current, self.started - HOUR)
            needs_build = self.last_built is None or next_start + HOUR + GRACE <= now
            before_prune = len(outbox.pending)
            outbox.prune(now)
            pruned = len(outbox.pending) != before_prune
            if missing_id or needs_build or pruned:
                async with self.sessions() as db:
                    config, outbox = await self._load(db)
                    if not self.on(config):
                        return
                    instance_id = config.get("instance_id")
                    if not isinstance(instance_id, str) or not instance_id:
                        instance_id = str(uuid.uuid4())
                        await save_setting(
                            db, SETTINGS_KEY, {**config, "enabled": True, "instance_id": instance_id}
                        )
                    if self.last_built is None:
                        self.last_built = current
                    start = max(self.last_built + HOUR, self.started - HOUR)
                    found: dict[str, int] | None = None
                    version = app_version(getattr(self.app, "version", None))
                    while start + HOUR + GRACE <= now:
                        hour = self.hours.pop(start, None) or Hour()
                        if found is None:
                            found = await accounts_per_broker(db)
                        report = build(instance_id, version, start, hour, found)
                        if report is not None and not outbox.add(body(report)):
                            log.warning("A usage statistics report was over the size limit and was dropped")
                        self.last_built = start
                        start += HOUR
                    for old in [key for key in self.hours if key <= self.last_built]:
                        del self.hours[old]
                    outbox.prune(now)
                    await self._save_outbox(db)
                    await db.commit()
            if not outbox.due(now):
                return
            sending = self.sending = asyncio.create_task(self._flush(self.generation), name="telemetry-send")
        try:
            await asyncio.wait([sending])
        except asyncio.CancelledError:
            sending.cancel()
            raise
        if not sending.cancelled() and sending.exception() is not None:
            log.warning("Sending usage statistics failed", exc_info=sending.exception())

    async def _flush(self, generation: int) -> None:
        while True:
            outbox = self.outbox
            if outbox is None or not outbox.due(self.clock()) or generation != self.generation:
                return
            report = outbox.pending[0]
            outcome = await self.post(self.url, report)
            async with self.lock:
                if generation != self.generation:
                    return
                outbox.apply(report, outcome, self.clock())
                if outcome.kind == INVALID and not self.warned_invalid:
                    self.warned_invalid = True
                    log.warning(
                        "The usage statistics server refused a report (HTTP %s); dropped", outcome.status
                    )
                async with self.sessions() as db:
                    await self._save_outbox(db)
                    await db.commit()
            if outcome.kind not in (SENT, INVALID):
                return

    async def set_enabled(self, enabled: bool) -> None:
        async with self.lock:
            async with self.sessions() as db:
                config, outbox = await self._load(db)
                self._forget()
                outbox.clear()
                self.last_built = hour_of(self.clock()) if enabled else None
                updated = {**config, "enabled": enabled, "opt_in": enabled}
                if enabled and not config.get("instance_id"):
                    updated["instance_id"] = str(uuid.uuid4())
                await save_setting(db, SETTINGS_KEY, updated)
                await self._save_outbox(db)
                await db.commit()
            self.recorder.set_enabled(enabled)
        await self._broadcast(enabled)

    async def reset_id(self) -> str:
        async with self.lock:
            async with self.sessions() as db:
                config, _ = await self._load(db)
                instance_id = str(uuid.uuid4())
                await save_setting(db, SETTINGS_KEY, {**config, "instance_id": instance_id})
                await db.commit()
        return instance_id

    async def status(self) -> dict[str, Any]:
        async with self.reads() as db:
            config, outbox = await self._load(db)
            await db.rollback()
        report = None
        if outbox.last_sent:
            report = {"kind": "sent", "body": outbox.last_sent, "at": outbox.last_sent_at}
        elif outbox.pending:
            report = {"kind": "pending", "body": outbox.pending[0], "at": None}
        enabled = self.on(config)
        return {
            "enabled": enabled,
            "instance_id": config.get("instance_id") if isinstance(config.get("instance_id"), str) else None,
            "endpoint": self.url,
            "docs_url": DOCS_URL,
            "pending": len(outbox.pending) if enabled else 0,
            "last_sent_at": outbox.last_sent_at,
            "problem": outbox.last_problem if enabled else None,
            "report": report,
        }

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Usage statistics tick failed", exc_info=True)
            await asyncio.sleep(TICK)


def start(app: Any) -> asyncio.Task:
    app.state.telemetry = Telemetry(app)
    return asyncio.create_task(app.state.telemetry.run(), name="telemetry")
