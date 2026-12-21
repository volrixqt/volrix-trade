from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from core.telemetry.counters import ERRORS, NAME, OPS, Hour

SCHEMA = 1
PERIOD_MINUTES = 60
MAX_BROKERS = 20
MAX_CALLS = 20
MAX_COUNT = 10_000_000
MAX_BYTES = 32 * 1024
VERSION = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
UNKNOWN_VERSION = "0.0.0"


def app_version(version: str | None) -> str:
    text = (version or "").strip()
    return text if VERSION.match(text) else UNKNOWN_VERSION


def count(value: float) -> int:
    return min(max(int(round(value)), 0), MAX_COUNT)


def period(start: int) -> str:
    return datetime.fromtimestamp(start, UTC).strftime("%Y-%m-%dT%H:00:00Z")


def broker_rows(hour: Hour, accounts: dict[str, int]) -> list[dict[str, Any]]:
    names = {broker for broker, _ in hour.calls} | {broker for broker, n in accounts.items() if n > 0}
    rows = []
    for broker in sorted(name for name in names if NAME.match(name)):
        calls = [
            {
                "op": op,
                "count": count(entry.count),
                "errors": {name: count(value) for name, value in zip(ERRORS, entry.errors, strict=True)},
                "latency_ms_buckets": [count(value) for value in entry.buckets],
            }
            for op in OPS
            if (entry := hour.calls.get((broker, op))) is not None and entry.count > 0
        ][:MAX_CALLS]
        held = count(accounts.get(broker, 0))
        if held == 0 and not calls:
            continue
        rows.append({"broker": broker, "accounts": held, "calls": calls})
    return rows[:MAX_BROKERS]


def build(
    instance_id: str, version: str, start: int, hour: Hour, accounts: dict[str, int]
) -> dict[str, Any] | None:
    brokers = broker_rows(hour, accounts)
    if not brokers:
        return None
    return {
        "schema": SCHEMA,
        "instance_id": instance_id,
        "app_version": app_version(version),
        "period_start": period(start),
        "period_minutes": PERIOD_MINUTES,
        "brokers": brokers,
    }


def body(report: dict[str, Any]) -> str:
    return json.dumps(report, separators=(",", ":"))
