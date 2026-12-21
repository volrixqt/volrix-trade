from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

KEY = "position_check"

LIMITS = {
    "every_seconds": (5, 300),
    "reads": (1, 10),
    "settle_seconds": (0, 120),
    "max_age_seconds": (0, 60),
    "unreadable_reads": (1, 60),
}
FLAGS = ("enabled",)


@dataclass(frozen=True)
class PositionCheck:
    enabled: bool = True
    every_seconds: int = 12
    reads: int = 2
    settle_seconds: int = 10
    max_age_seconds: int = 5
    unreadable_reads: int = 5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULTS = PositionCheck()


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number == value or isinstance(value, str) else None


def check(data: Mapping[str, Any], base: PositionCheck = DEFAULTS) -> tuple[PositionCheck, dict[str, str]]:
    values = base.to_dict()
    errors: dict[str, str] = {}
    for name, value in data.items():
        if name in FLAGS:
            if isinstance(value, bool):
                values[name] = value
            else:
                errors[name] = "Use true or false."
        elif name in LIMITS:
            low, high = LIMITS[name]
            number = _int(value)
            if number is None or not low <= number <= high:
                errors[name] = f"Use a whole number from {low} to {high}."
            else:
                values[name] = number
        else:
            errors[name] = "Unknown setting."
    return PositionCheck(**values), errors


def load(data: Mapping[str, Any] | None) -> PositionCheck:
    known = {k: v for k, v in (data or {}).items() if k in FLAGS or k in LIMITS}
    settings, errors = check(known)
    if not errors:
        return settings
    return check({k: v for k, v in known.items() if k not in errors})[0]
