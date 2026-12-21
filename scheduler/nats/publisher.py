from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from core.messaging.messaging import AUTO_LOGIN, encode

from ..jobs.logins import LoginRun
from ..jobs.registry import Job

log = logging.getLogger("volrix.scheduler")

ATTEMPTS = 3
FIRST_DELAY = 2.0
MAX_DELAY = 60.0
PUBLISH_TIMEOUT = 5


class Publisher:
    def __init__(self, js, attempts: int = ATTEMPTS, first_delay: float = FIRST_DELAY) -> None:
        self.js = js
        self.attempts = max(1, attempts)
        self.first_delay = first_delay

    async def __call__(self, job: Job, run_at: datetime, reason: str) -> bool:
        payload, msg_id = job.message(run_at, reason)
        return await self.send(job.subject, payload, msg_id, reason)

    async def login(self, run: LoginRun) -> bool:
        payload, msg_id = run.message()
        return await self.send(AUTO_LOGIN, payload, msg_id, f"{run.reason}, account {run.schedule.account_id}")

    async def send(self, subject: str, payload: dict, msg_id: str, reason: str) -> bool:
        delay = self.first_delay
        for attempt in range(1, self.attempts + 1):
            try:
                ack = await self.js.publish(
                    subject, encode(payload), headers={"Nats-Msg-Id": msg_id}, timeout=PUBLISH_TIMEOUT
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Publishing %s failed (%s), attempt %s", subject, type(exc).__name__, attempt)
                if attempt < self.attempts:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, MAX_DELAY)
                continue
            log.info(
                "Published %s (%s, for %s)%s",
                subject,
                reason,
                payload["scheduled_for"],
                " [duplicate, already queued]" if getattr(ack, "duplicate", False) else "",
            )
            return True
        log.error(
            "Couldn't publish %s (%s, for %s) after %d attempts; it stays queued and is retried on the next tick",
            subject,
            reason,
            payload["scheduled_for"],
            self.attempts,
        )
        return False
