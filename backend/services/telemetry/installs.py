from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...config.settings import settings
from ...database.auth import user_exists
from ...database.session import ReadSessionLocal, SessionLocal
from ...database.updates import load_setting, save_setting
from ...models.users import OWNER_ID
from .report import app_version
from .sender import LATER, SENT, THROTTLED, Outcome, endpoint, http_post

log = logging.getLogger("volrix.telemetry")

SETTINGS_KEY = "install_count"
USAGE_KEY = "telemetry"
TICK = 300.0
EVERY = 24 * 3600.0
RETRY = 3600.0


def install_endpoint(volrix_api_url: str, env: dict[str, str] | None = None) -> str:
    return f"{endpoint(volrix_api_url, env).rstrip('/').rpartition('/')[0]}/install"


async def owner_exists(db: AsyncSession) -> bool:
    return await user_exists(db, OWNER_ID)


class InstallCount:
    def __init__(
        self,
        version: str | None,
        *,
        post: Callable[[str, str], Awaitable[Outcome]] = http_post,
        owner: Callable[[Any], Awaitable[bool]] = owner_exists,
        clock: Callable[[], float] = time.time,
        url: str | None = None,
        sessions: Callable[[], Any] = SessionLocal,
        reads: Callable[[], Any] = ReadSessionLocal,
    ) -> None:
        self.version = app_version(version)
        self.post = post
        self.owner = owner
        self.clock = clock
        self.url = url or install_endpoint(settings.volrix_api_internal_url or settings.volrix_api_url)
        self.sessions = sessions
        self.reads = reads
        self.retry_at = 0.0

    async def _load(self, db: Any) -> tuple[dict[str, Any], bool]:
        config = await load_setting(db, SETTINGS_KEY)
        chosen = config.get("enabled")
        if isinstance(chosen, bool):
            return config, chosen
        # Someone who switched usage statistics off never asked to be counted.
        usage = await load_setting(db, USAGE_KEY)
        return config, usage.get("opt_in") is not False

    def _due(self, config: dict[str, Any], now: float) -> bool:
        sent = config.get("sent_at")
        if not isinstance(sent, (int, float)) or config.get("sent_version") != self.version:
            return True
        return not 0 <= now - sent < EVERY

    async def tick(self) -> None:
        now = self.clock()
        if now < self.retry_at:
            return
        async with self.reads() as db:
            config, enabled = await self._load(db)
            if not enabled or not self._due(config, now) or not await self.owner(db):
                return
        if not isinstance(config.get("id"), str):
            async with self.sessions() as db:
                config, enabled = await self._load(db)
                if not enabled:
                    return
                config = {**config, "id": config.get("id") or str(uuid.uuid4())}
                await save_setting(db, SETTINGS_KEY, config)
                await db.commit()
        body = json.dumps({"install_id": config["id"], "app_version": self.version}, separators=(",", ":"))
        outcome = await self.post(self.url, body)
        if outcome.kind != SENT:
            wait = RETRY if outcome.kind in (LATER, THROTTLED) else EVERY
            self.retry_at = now + max(wait, min(outcome.retry_after or 0.0, EVERY))
            return
        async with self.sessions() as db:
            config = await load_setting(db, SETTINGS_KEY)
            await save_setting(db, SETTINGS_KEY, {**config, "sent_at": now, "sent_version": self.version})
            await db.commit()

    async def set_enabled(self, enabled: bool) -> None:
        async with self.sessions() as db:
            config = await load_setting(db, SETTINGS_KEY)
            await save_setting(db, SETTINGS_KEY, {**config, "enabled": enabled})
            await db.commit()

    async def status(self) -> dict[str, Any]:
        async with self.reads() as db:
            config, enabled = await self._load(db)
        sent = config.get("sent_at")
        return {
            "enabled": enabled,
            "id": config.get("id"),
            "endpoint": self.url,
            "last_sent_at": datetime.fromtimestamp(sent, UTC).isoformat(timespec="seconds")
            if isinstance(sent, (int, float))
            else None,
        }

    async def run(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Counting this install failed", exc_info=True)


def start(app: Any) -> asyncio.Task:
    app.state.install_count = InstallCount(getattr(app, "version", None))
    return asyncio.create_task(app.state.install_count.run(), name="install-count")
