from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from core.marketdata.history import HistoryPlan
from core.messaging.messaging import CALENDAR_SNAPSHOT, HISTORY_FINISHED, decode, encode
from core.scheduling.market_calendar import Calendar

from ..config.control import FINISHED_TIMEOUT

log = logging.getLogger("volrix.history")


class RequestsMixin:
    async def fetch_plan(self, reason: str) -> HistoryPlan | None:
        try:
            data = await self.keeper.build_plan(reason)
        except Exception as exc:
            log.exception("Couldn't build the history plan")
            self.message = f"The history plan failed ({type(exc).__name__})."
            return None
        if not data.get("ok"):
            self.message = data.get("error") or "The history plan couldn't be built."
            log.warning("History plan: %s", self.message)
            return None
        for warning in data.get("warnings") or []:
            log.info("History plan: %s", warning)
        name = data.get("file")
        if not name:
            log.info("History is up to date (%s)", reason)
            return None
        path = self.spool / Path(str(name)).name
        try:
            plan = await asyncio.to_thread(HistoryPlan.read, path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.message = f"Couldn't read the history plan ({type(exc).__name__})."
            log.warning(self.message)
            return None
        finally:
            path.unlink(missing_ok=True)
        return plan

    async def ingest(self, run: str, name: str, items: list[list[Any]]) -> dict[str, Any]:
        data = await self.keeper.ingest({"run": run, "file": name, "items": items})
        if data.get("ok") and not self.halt:
            self.greeks_wanted = True
            self.wake.set()
        return data

    async def ingest_daily(self, run: str, name: str, items: list[list[Any]]) -> dict[str, Any]:
        return await self.keeper.daily_ingest({"run": run, "file": name, "items": items})

    async def report(self, summary: dict[str, Any]) -> None:
        try:
            await self.keeper.run_reported(summary)
        except Exception:
            log.exception("Couldn't finish the history run in the store")
        try:
            reply = await self.nc.request(HISTORY_FINISHED, encode(summary), timeout=FINISHED_TIMEOUT)
        except Exception as exc:
            log.warning("Couldn't report the history run (%s)", type(exc).__name__)
            return
        data = decode(reply.data)
        if not data.get("ok"):
            log.warning("Reporting the history run: %s", data.get("error"))

    async def fetch_calendar(self) -> None:
        try:
            reply = await self.nc.request(CALENDAR_SNAPSHOT, encode({}), timeout=10)
        except Exception as exc:
            log.warning("No answer on %s (%s)", CALENDAR_SNAPSHOT, type(exc).__name__)
            return
        data = decode(reply.data)
        if not data.get("ok") or not isinstance(data.get("calendar"), dict):
            return
        try:
            self.calendar = Calendar.from_snapshot(data["calendar"])
        except (KeyError, TypeError, ValueError):
            log.warning("Ignored a malformed calendar snapshot")
            return
        self.loaded["calendar"] = True
        log.info("Market calendar loaded (revision %s)", data["calendar"].get("revision"))
