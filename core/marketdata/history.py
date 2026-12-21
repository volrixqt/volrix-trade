from __future__ import annotations

import gzip
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from ..scheduling.market_calendar import IST, Calendar
from .plan import BrokerToken, PlanAccount
from .ticks import CALENDAR_SEGMENT, split_key

SPOT = "spot"
EQUITY = "equity"
FUTURE = "future"
OPTION = "option"
DAILY = "daily"
KINDS = (SPOT, EQUITY, FUTURE, OPTION)
KIND_OF_TYPE = {"INDEX": SPOT, "EQ": EQUITY, "FUT": FUTURE, "CE": OPTION, "PE": OPTION}

CSV_COLUMNS = ("key", "minute", "open", "high", "low", "close", "volume", "oi", "source")
DEFAULT_SPOOL = "/spool"
SETTLE = timedelta(minutes=15)
SEARCH_BACK_DAYS = 10
SERIES_RANKS = 3
BACKFILL_NO_ACCOUNT = "No logged-in account lists it."
MOMENT_HELP = "Use a date like 2026-11-19 or epoch milliseconds."


def spool_dir() -> Path:
    return Path(os.environ.get("HISTORY_SPOOL", "").strip() or DEFAULT_SPOOL)


def day_start_ms(day: date) -> int:
    return int(datetime.combine(day, time(0), IST).timestamp() * 1000)


def day_bounds_ms(start: date, end: date) -> tuple[int, int]:
    return day_start_ms(start), day_start_ms(end + timedelta(days=1)) - 1


def ist_day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, IST).date()


def parse_moment(value: Any, end: bool) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(MOMENT_HELP)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise ValueError(MOMENT_HELP) from None
    low, high = day_bounds_ms(day, day)
    return high if end else low


def calendar_segment(key: str) -> str:
    return CALENDAR_SEGMENT[split_key(key)[0]]


def closed_through(calendar: Calendar, segment: str, now: datetime, settle: timedelta = SETTLE) -> date:
    local = now.astimezone(IST)
    for offset in range(SEARCH_BACK_DAYS + 1):
        day = local.date() - timedelta(days=offset)
        resolved = calendar.day(segment, day)
        if not resolved.open:
            continue
        if datetime.combine(day, resolved.sessions[-1].end, IST) + settle <= local:
            return day
    return local.date() - timedelta(days=SEARCH_BACK_DAYS + 1)


@dataclass(frozen=True)
class WorkItem:
    key: str
    symbol: str
    kind: str
    start: date
    end: date
    lot_size: int = 0
    stop_on_empty: bool = False
    tokens: dict[str, BrokerToken] = field(default_factory=dict)

    @property
    def segment(self) -> str:
        return split_key(self.key)[0]


def item_row(item: WorkItem) -> list[Any]:
    return [
        item.key,
        item.symbol,
        item.kind,
        item.start.isoformat(),
        item.end.isoformat(),
        item.lot_size,
        1 if item.stop_on_empty else 0,
        {b: [t.token, t.exchange, t.symbol, t.lot_size] for b, t in item.tokens.items()},
    ]


def row_item(row: list[Any]) -> WorkItem:
    key, symbol, kind, start, end, lot_size, stop, tokens = row
    split_key(key)
    return WorkItem(
        key=key,
        symbol=symbol,
        kind=kind,
        start=date.fromisoformat(start),
        end=date.fromisoformat(end),
        lot_size=int(lot_size or 0),
        stop_on_empty=bool(stop),
        tokens={
            b: BrokerToken(str(t[0]), str(t[1]), str(t[2]), int(t[3]) if len(t) > 3 else 0)
            for b, t in tokens.items()
        },
    )


@dataclass
class HistoryPlan:
    id: str
    built_at: str
    reason: str = ""
    open_interest: bool = True
    split: bool = False
    accounts: list[PlanAccount] = field(default_factory=list)
    items: list[WorkItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    windows: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    daily: list[WorkItem] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "id": self.id,
            "built_at": self.built_at,
            "reason": self.reason,
            "open_interest": self.open_interest,
            "split": self.split,
            "accounts": [[a.id, a.broker, a.label] for a in self.accounts],
            "items": [item_row(i) for i in self.items],
            "warnings": self.warnings,
        }
        if self.windows:
            payload["windows"] = {key: list(window) for key, window in self.windows.items()}
        if self.daily:
            payload["daily"] = [item_row(i) for i in self.daily]
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> HistoryPlan:
        return cls(
            id=str(data.get("id") or ""),
            built_at=str(data.get("built_at") or ""),
            reason=str(data.get("reason") or ""),
            open_interest=bool(data.get("open_interest", True)),
            split=bool(data.get("split", False)),
            accounts=[PlanAccount(int(a), str(b), str(label)) for a, b, label in data.get("accounts") or []],
            items=[row_item(row) for row in data.get("items") or []],
            warnings=list(data.get("warnings") or []),
            windows={
                str(key): (int(window[0]), int(window[1]), int(window[2]))
                for key, window in (data.get("windows") or {}).items()
            },
            daily=[row_item(row) for row in data.get("daily") or []],
        )

    def write(self, path: Path) -> None:
        partial = path.with_suffix(path.suffix + ".partial")
        with gzip.open(partial, "wt", encoding="utf-8", compresslevel=3) as handle:
            json.dump(self.to_payload(), handle, separators=(",", ":"))
        os.replace(partial, path)

    @classmethod
    def read(cls, path: Path) -> HistoryPlan:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return cls.from_payload(json.load(handle))
