from __future__ import annotations

import logging
import time
from datetime import datetime

from core.marketdata import plan as plans
from core.marketdata.plan import StreamPlan
from core.marketdata.settings import load as load_settings
from core.messaging.messaging import (
    CALENDAR_SNAPSHOT,
    MARKET_DATA_SETTINGS,
    STREAM_PLAN,
    decode,
    encode,
)
from core.scheduling.market_calendar import ALL_WEEK, Calendar

from ..config.control import PLAN_TIMEOUT
from ..control.status import iso

log = logging.getLogger("volrix.stream")


class RequestsMixin:
    async def ask(self, subject: str, payload: dict | None = None, wait: float = 10.0) -> dict | None:
        try:
            reply = await self.nc.request(subject, encode(payload or {}), timeout=wait)
        except Exception as exc:
            log.warning("No answer on %s (%s)", subject, type(exc).__name__)
            return None
        data = decode(reply.data)
        if not data.get("ok"):
            log.warning("%s: %s", subject, data.get("error"))
            return None
        return data

    async def fetch_calendar(self) -> None:
        data = await self.ask(CALENDAR_SNAPSHOT)
        if data and isinstance(data.get("calendar"), dict):
            try:
                self.calendar = Calendar.from_snapshot(data["calendar"])
            except (KeyError, TypeError, ValueError):
                log.warning("Ignored a malformed calendar snapshot")
                return
            self.sessions.set_calendar(self.calendar)
            self.greeks.set_calendar(self.calendar)
            self.loaded["calendar"] = True
            log.info("Market calendar loaded (revision %s)", data["calendar"].get("revision"))

    async def fetch_settings(self) -> None:
        data = await self.ask(MARKET_DATA_SETTINGS)
        if data is None:
            return
        self.apply_settings(
            load_settings(data.get("settings") if isinstance(data.get("settings"), dict) else {})
        )
        self.loaded["settings"] = True

    async def fetch_plan(
        self, quotes: bool, summary: bool = True, round_the_clock: bool = False, keep: list[str] | None = None
    ) -> StreamPlan | None:
        request = {
            "quotes": quotes,
            "keep": self.round_the_clock_keys() if keep is None else keep,
            "round_the_clock": round_the_clock,
        }
        try:
            reply = await self.nc.request(STREAM_PLAN, encode(request), timeout=PLAN_TIMEOUT)
        except Exception as exc:
            self.message = f"The backend didn't send the stream plan ({type(exc).__name__})."
            log.warning(self.message)
            return None
        data = plans.unpack(reply.data)
        if not data.get("ok"):
            self.message = data.get("error") or "The backend couldn't build the stream plan."
            log.warning("Stream plan: %s", self.message)
            return None
        plan = StreamPlan.from_payload(data)
        self.message = None
        if round_the_clock:
            self.segments = {s for s in self.segments if s not in ALL_WEEK} | plan.segments
        else:
            self.plan_fetched = time.monotonic()
            self.segments = plan.segments
        if not summary:
            return plan
        try:
            self.refresh_at = datetime.fromisoformat(plan.refresh_at) if plan.refresh_at else None
        except ValueError:
            self.refresh_at = None
        self.plan_summary = {
            "day": plan.day,
            "built_at": plan.built_at,
            "instruments": len(plan.instruments),
            "accounts": {str(a.id): {"broker": a.broker, "label": a.label} for a in plan.accounts.values()},
            "segments": sorted(plan.segments),
            "warnings": plan.warnings[:20],
            "errors": plan.errors[:20],
            "with_backup": sum(1 for i in plan.instruments if i.backup is not None),
            "hot_backup": sum(1 for i in plan.instruments if i.hot),
            "refresh_at": iso(self.refresh_at),
        }
        return plan
