from __future__ import annotations

import logging
from typing import Any

from .candles import candles_view
from .continuous import continuous_view
from .daily import daily_view
from .quotes import closes_before_view, last_stored_view, straddle_open_view
from .straddles import straddles_view
from .summary import delete_stored, instruments_view, series_view, summary_view

log = logging.getLogger("volrix.history.read")

NOT_OPEN = "The history store isn't open."
UNAVAILABLE = 503
BAD_REQUEST = 400
EMPTY = {"last_stored": {"rows": []}, "closes_before": {"closes": {}}, "straddle_open": {"open": None}}


class ViewError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class ViewsMixin:
    async def view(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "summary":
            return await summary_view(self.summaries, self.store, self.ready, self.jobs)
        store = await self.ready()
        if name == "candles":
            return await candles_view(store, self.redis, args)
        if name == "continuous":
            return await continuous_view(store, self.redis, args)
        if name == "straddles":
            return await straddles_view(store, self.redis, args)
        if name == "daily":
            return await daily_view(store, args)
        if name in EMPTY and store is None:
            return dict(EMPTY[name])
        if name == "last_stored":
            return await last_stored_view(store, args)
        if name == "closes_before":
            return await closes_before_view(store, args)
        if name == "straddle_open":
            return await straddle_open_view(store, args)
        if name not in ("instruments", "series"):
            raise ViewError(BAD_REQUEST, f"Unknown history view {name!r}.")
        if store is None:
            raise ViewError(UNAVAILABLE, NOT_OPEN)
        if name == "instruments":
            return await instruments_view(store, args)
        return await series_view(store)

    async def delete(self, payload: dict[str, Any]) -> dict[str, Any]:
        store = await self.ready()
        if store is None:
            return {"ok": False, "status": UNAVAILABLE, "error": NOT_OPEN}
        keys = payload.get("keys")
        if keys is not None and not isinstance(keys, list):
            return {"ok": False, "status": BAD_REQUEST, "error": "keys is a list of instrument keys."}
        reply = await delete_stored(
            store, None if keys is None else [str(k) for k in keys], set(payload.get("keep") or [])
        )
        if reply["instruments"]:
            log.info(
                "Deleted the stored history of %d instrument(s), %d candles",
                reply["instruments"],
                reply["rows"],
            )
        return reply
