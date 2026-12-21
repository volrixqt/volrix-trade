from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from core.marketdata.history import HistoryPlan
from core.messaging.messaging import HISTORY_BACKFILL_FINISHED, decode, encode

from ..backfill.records import Request
from ..config.backfill import REPORT_TIMEOUT

log = logging.getLogger("volrix.history.backfill")


class BackfillRequestsMixin:
    async def plan(self, request: Request) -> tuple[HistoryPlan | None, dict[str, Any]]:
        payload = {"id": request.id, "reason": request.reason, "keys": [list(k) for k in request.keys]}
        try:
            data = await self.planner(payload)
        except Exception as exc:
            log.exception("Couldn't plan the backfill")
            return None, {"ok": False, "error": f"The backfill plan failed ({type(exc).__name__})."}
        if not data.get("ok"):
            return None, data
        if not data.get("file"):
            if data.get("items"):
                return None, {**data, "ok": False, "error": "The backfill plan file is missing."}
            return None, data
        path = self.spool / Path(str(data["file"])).name
        try:
            plan = await asyncio.to_thread(HistoryPlan.read, path)
        except Exception as exc:
            return None, {
                **data,
                "ok": False,
                "error": f"Couldn't read the backfill plan ({type(exc).__name__}).",
            }
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Couldn't remove the backfill plan %s (%s)", path.name, type(exc).__name__)
        return plan, data

    async def report(self, summary: dict[str, Any]) -> None:
        try:
            reply = await self.nc.request(HISTORY_BACKFILL_FINISHED, encode(summary), timeout=REPORT_TIMEOUT)
        except Exception as exc:
            log.warning("Couldn't report the backfill (%s)", type(exc).__name__)
            return
        data = decode(reply.data)
        if not data.get("ok"):
            log.warning("Reporting the backfill: %s", data.get("error"))
