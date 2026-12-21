from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from core.scheduling.market_calendar import IST

MINUTE = timedelta(minutes=1)
MINUTE_MS = 60_000


def naive_ist(minute_ms: int) -> datetime:
    return datetime.fromtimestamp(minute_ms / 1000, IST).replace(tzinfo=None)


def candle_iso(candle: datetime) -> str:
    return candle.replace(tzinfo=IST).isoformat()


def naive_stamp(value: Any) -> datetime | None:
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    elif hasattr(value, "astype") and not isinstance(value, datetime):
        try:
            value = value.astype("datetime64[us]").item()
        except (TypeError, ValueError):
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        value = value.astimezone(IST).replace(tzinfo=None)
    return datetime(value.year, value.month, value.day, value.hour, value.minute, value.second)


def snapshot_day(snapshot: dict[str, Any]) -> date | None:
    for name in ("exit_at", "updated_at", "created_at"):
        text = snapshot.get(name)
        if not text:
            continue
        try:
            moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(IST).date()
    return None
