from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from core.scheduling.market_calendar import IST

from ...database import strategies as queries
from ...database.session import ReadSessionLocal, SessionLocal
from ..monitor.day_pnl import Starts, day_starts, today_amounts
from . import pnl

log = logging.getLogger("volrix.strategies.mtm")

AFTER_MINUTE = 5.0

Key = tuple[int, int, str]


@dataclass
class Point:
    booked: float = 0.0
    open: float | None = 0.0
    held: float = 0.0
    open_legs: int = 0
    day_booked: float = 0.0
    day_open: float | None = 0.0

    @property
    def total(self) -> float | None:
        return None if self.open is None else self.booked + self.open

    def values(self, digits: int) -> tuple:
        rounded = None if self.open is None else round(self.open, digits)
        total = None if self.total is None else round(self.total, digits)
        day = (None, None) if self.day_open is None else (round(self.day_booked, digits), round(self.day_open, digits))
        return round(self.booked, digits), rounded, total, round(self.held, 8), self.open_legs, *day

    def add(self, open_value: float | None, day_open: float | None, day_booked: float) -> None:
        self.open = None if open_value is None or self.open is None else self.open + open_value
        self.day_open = None if day_open is None or self.day_open is None else self.day_open + day_open
        self.day_booked += day_booked


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def points(
    snapshots: list[dict[str, Any]], marks: dict[str, pnl.Mark], starts: Starts, today: str
) -> dict[Key, Point]:
    out: dict[Key, Point] = defaultdict(Point)
    for snapshot in snapshots:
        strategy = str(snapshot.get("strategy_id") or "")
        if not strategy.isdigit():
            continue
        currency = pnl.currency_of(snapshot)
        digits = pnl.DIGITS[currency]
        mark = marks.get(str(snapshot.get("instrument") or ""))
        price = mark[0] if mark is not None else None
        for account in snapshot.get("accounts") or []:
            if not isinstance(account, dict):
                continue
            try:
                account_id = int(account.get("account_id"))
            except (TypeError, ValueError):
                continue
            point = out[(int(strategy), account_id, currency)]
            booked = account.get("pnl")
            if booked is None:
                booked = pnl.account_booked(snapshot.get("side"), account, snapshot.get("lot_size"), digits)
            booked = _number(booked)
            point.booked += booked
            held = max(_number(account.get("entered")) - _number(account.get("exited")), 0.0)
            value: float | None = 0.0
            if held > 0:
                point.held += held
                point.open_legs += 1
                value = pnl.open_pnl(
                    snapshot.get("side"), account.get("entry_avg"), price, held, snapshot.get("lot_size"), digits
                )
            point.add(value, *today_amounts(snapshot, account, starts, today, held, value, booked))
    return dict(out)


class Recorder:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.redis = getattr(app.state, "redis", None)
        self.last: dict[Key, tuple] = {}

    async def snapshots(self, day: date) -> list[dict[str, Any]]:
        async with ReadSessionLocal() as db:
            rows = await queries.leg_snapshots_of_day(db, day, datetime.combine(day, time(0), tzinfo=IST))
            return [row for row in rows if isinstance(row, dict)]

    def rows(
        self,
        minute: datetime,
        day: date,
        snapshots: list[dict[str, Any]],
        marks: dict[str, pnl.Mark],
        starts: Starts,
    ) -> list[dict[str, Any]]:
        rows = []
        for key, point in points(snapshots, marks, starts, day.isoformat()).items():
            values = point.values(pnl.DIGITS[key[2]])
            remembered = self.last.get(key)
            if point.held <= 0 and remembered is not None and remembered[1:] == (day, *values):
                continue
            self.last[key] = (minute, day, *values)
            booked, open_value, total, held, open_legs, day_booked, day_open = values
            rows.append(
                {
                    "strategy_id": key[0],
                    "account_id": key[1],
                    "currency": key[2],
                    "day": day,
                    "minute": minute,
                    "booked": booked,
                    "open": open_value,
                    "total": total,
                    "held": held,
                    "open_legs": open_legs,
                    "day_booked": day_booked,
                    "day_open": day_open,
                }
            )
        return rows

    async def record(self, minute: datetime) -> int:
        day = minute.astimezone(IST).date()
        snapshots = await self.snapshots(day)
        if not snapshots:
            return 0
        keys = {str(s.get("instrument") or "") for s in snapshots}
        marks = await pnl.marks(self.redis, keys) if self.redis is not None else {}
        starts = await day_starts(self.app, snapshots, day.isoformat())
        rows = self.rows(minute, day, snapshots, marks, starts)
        if not rows:
            return 0
        async with SessionLocal() as db:
            await queries.upsert_pnl_points(db, rows)
            await db.commit()
        return len(rows)


def minute_of(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(second=0, microsecond=0)


async def run(app) -> None:
    recorder = Recorder(app)
    while True:
        now = datetime.now(UTC)
        start = minute_of(now)
        wait = (start + timedelta(minutes=1) - now).total_seconds() + AFTER_MINUTE
        await asyncio.sleep(max(wait, 0.0))
        try:
            await recorder.record(minute_of(datetime.now(UTC)))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Recording strategy P&L failed")


async def series(db, strategy_ids: list[int] | None, day: date, account_id: int | None = None) -> list[dict]:
    rows = await queries.pnl_points(db, strategy_ids, day, account_id)
    grouped: dict[Key, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[(row.strategy_id, row.account_id, row.currency)].append(
            {
                "at": row.minute,
                "booked": row.booked,
                "open": row.open,
                "total": row.total,
                "held": row.held,
                "open_legs": row.open_legs,
                "day_booked": row.day_booked,
                "day_open": row.day_open,
            }
        )
    out = []
    for (strategy_id, account, currency), found in grouped.items():
        totals = [p["total"] for p in found if p["total"] is not None]
        out.append(
            {
                "strategy_id": strategy_id,
                "account_id": account,
                "currency": currency,
                "points": found,
                "last": found[-1],
                "high": max(totals) if totals else None,
                "low": min(totals) if totals else None,
            }
        )
    return out
