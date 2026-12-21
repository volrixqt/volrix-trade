from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

HEARTBEAT = Path("/tmp/history-heartbeat")
DEBOUNCE = 30.0
RETRY_AFTER = timedelta(minutes=15)
FINISHED_TIMEOUT = 30.0
DURABLE = "history-sync"
BACKFILL_DURABLE = "history-backfill"
BACKFILL_ACK_WAIT = 60
BACKFILL_HANDLERS = 200
BACKFILL_FETCH_WAIT = 5
STOP_GRACE = 20.0
STREAM_REASONS = ("start", "plan")
RECENT_RUNS = 10


def workers_from_env() -> int | None:
    text = (os.environ.get("HISTORY_WORKERS") or "").strip()
    if not text:
        return None
    try:
        return max(1, min(int(text), 32))
    except ValueError:
        return None
