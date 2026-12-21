from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from .report import MAX_BYTES

TIMEOUT = 5.0
KEEP_SECONDS = 24 * 3600
KEEP_REPORTS = 24
MIN_RETRY = 300.0
MAX_RETRY = 3600.0
MAX_RETRY_AFTER = 6 * 3600.0
USER_AGENT = "volrix-trade"

SENT = "sent"
INVALID = "invalid"
THROTTLED = "throttled"
LATER = "later"


@dataclass(frozen=True)
class Outcome:
    kind: str
    status: int | None = None
    retry_after: float | None = None


Post = Callable[[str, str], Awaitable[Outcome]]


def endpoint(volrix_api_url: str, env: dict[str, str] | None = None) -> str:
    override = ((os.environ if env is None else env).get("TELEMETRY_URL") or "").strip()
    return override or f"{volrix_api_url.rstrip('/')}/telemetry/live"


def retry_after(value: str | None) -> float | None:
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and seconds >= 0 else None


def outcome_of(status: int, headers: httpx.Headers | dict[str, str] | None = None) -> Outcome:
    if status == 202 or status == 200:
        return Outcome(SENT, status)
    if status in (400, 413, 422):
        return Outcome(INVALID, status)
    if status == 429:
        return Outcome(THROTTLED, status, retry_after((headers or {}).get("retry-after")))
    return Outcome(LATER, status)


async def http_post(url: str, body: str, transport: httpx.AsyncBaseTransport | None = None) -> Outcome:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport, follow_redirects=False) as client:
            response = await client.post(
                url,
                content=body.encode(),
                headers={"content-type": "application/json", "user-agent": USER_AGENT},
            )
    except Exception:
        return Outcome(LATER)
    return outcome_of(response.status_code, response.headers)


def started(body: str) -> float | None:
    try:
        value = json.loads(body).get("period_start")
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


@dataclass
class Outbox:
    pending: list[str] = field(default_factory=list)
    last_sent: str | None = None
    last_sent_at: str | None = None
    last_problem: str | None = None
    retry_at: float = 0.0
    backoff: float = MIN_RETRY

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Outbox:
        pending = [item for item in data.get("pending") or [] if isinstance(item, str)]
        sent = data.get("last_sent")
        return cls(
            pending=pending,
            last_sent=sent if isinstance(sent, str) else None,
            last_sent_at=data.get("last_sent_at") if isinstance(data.get("last_sent_at"), str) else None,
            last_problem=data.get("last_problem") if isinstance(data.get("last_problem"), str) else None,
            retry_at=float(data.get("retry_at") or 0.0),
            backoff=min(max(float(data.get("backoff") or MIN_RETRY), MIN_RETRY), MAX_RETRY),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "pending": self.pending,
            "last_sent": self.last_sent,
            "last_sent_at": self.last_sent_at,
            "last_problem": self.last_problem,
            "retry_at": self.retry_at,
            "backoff": self.backoff,
        }

    def add(self, body: str) -> bool:
        if len(body.encode()) > MAX_BYTES:
            return False
        self.pending.append(body)
        return True

    def prune(self, now: float) -> int:
        before = len(self.pending)
        kept = [body for body in self.pending if (started(body) or 0.0) >= now - KEEP_SECONDS]
        self.pending = kept[-KEEP_REPORTS:]
        return before - len(self.pending)

    def clear(self) -> None:
        self.pending.clear()
        self.retry_at = 0.0
        self.backoff = MIN_RETRY
        self.last_problem = None

    def due(self, now: float) -> bool:
        return bool(self.pending) and now >= self.retry_at

    def apply(self, body: str, outcome: Outcome, now: float) -> None:
        if outcome.kind in (SENT, INVALID):
            if body in self.pending:
                self.pending.remove(body)
            if outcome.kind == SENT:
                self.last_sent = body
                self.last_sent_at = datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")
                self.last_problem = None
            else:
                self.last_problem = f"The server refused a report (HTTP {outcome.status}); it was dropped."
            self.backoff = MIN_RETRY
            self.retry_at = 0.0
            return
        wait = self.backoff
        if outcome.kind == THROTTLED:
            self.last_problem = "The server asked to slow down; retrying later."
            if outcome.retry_after is not None:
                wait = max(wait, min(outcome.retry_after, MAX_RETRY_AFTER))
        else:
            where = f"HTTP {outcome.status}" if outcome.status else "no answer"
            self.last_problem = f"Couldn't send ({where}); retrying later."
        self.retry_at = now + wait
        self.backoff = min(self.backoff * 2, MAX_RETRY)
