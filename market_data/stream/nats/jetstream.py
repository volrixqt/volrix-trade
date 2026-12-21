from __future__ import annotations

import logging
import time
import uuid
from datetime import date
from typing import Any

from core.marketdata import store
from core.messaging.messaging import (
    HISTORY_BACKFILL,
    UPDATES_NEW,
    encode,
)

from ..config.control import BACKFILL_KEYS
from ..queues.stages import Stage

log = logging.getLogger("volrix.stream")


class AlertStage(Stage):
    def __init__(self, js) -> None:
        super().__init__("alerts", 10_000)
        self.js = js

    async def handle(self, items: list[dict[str, Any]]) -> None:
        for payload in items:
            if self.js is None:
                continue
            await self.js.publish(
                UPDATES_NEW, encode(payload), headers={"Nats-Msg-Id": f"u:{uuid.uuid4().hex}"}, timeout=5
            )


class BackfillStage(Stage):
    def __init__(self, js, redis=None) -> None:
        super().__init__("backfill", 1_000)
        self.js = js
        self.redis = redis
        self.request_index = 0
        self.part_start = 0
        self.marked = False

    async def mark(self, part: dict[str, Any]) -> None:
        if self.redis is None:
            return
        keys = part["keys"]
        entry = store.pending_entry(
            store.backfill_exchanges(key for key, _, _ in keys),
            len(keys),
            max((until for _, _, until in keys), default=0),
            int(time.time() * 1000),
            tracked=True,
        )
        try:
            await store.mark_backfill(
                self.redis,
                date.fromisoformat(part["day"]),
                f"{part['id']}:{part['part']}",
                entry,
                (key for key, _, _ in keys),
            )
        except Exception as exc:
            log.warning("Couldn't record the pending backfill (%s)", type(exc).__name__)

    async def handle(self, items: list[dict[str, Any]]) -> None:
        if self.js is None:
            return
        while self.request_index < len(items):
            request = items[self.request_index]
            keys = request["keys"]
            for start in range(self.part_start, len(keys), BACKFILL_KEYS):
                part = {**request, "keys": keys[start : start + BACKFILL_KEYS], "part": start}
                if not self.marked:
                    await self.mark(part)
                    self.marked = True
                await self.js.publish(
                    HISTORY_BACKFILL,
                    encode(part),
                    headers={"Nats-Msg-Id": f"b:{request['id']}:{start}"},
                    timeout=5,
                )
                self.marked = False
                self.part_start = start + BACKFILL_KEYS
            self.part_start = 0
            self.request_index += 1
        self.request_index = 0


def backfill_request(day: str, summary: dict[str, Any]) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:12], "day": day, **summary}
