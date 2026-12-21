from __future__ import annotations

from datetime import date

RUN = "run"
SKIP = "skip"
ACTIONS = (RUN, SKIP)


def day_overrides_key(strategy_id: int | str) -> str:
    return f"strategy:days:{strategy_id}"


def day_field(day: date) -> str:
    return day.isoformat()
