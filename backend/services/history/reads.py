from __future__ import annotations

import asyncio
import json
import logging
import zlib
from typing import Any

from fastapi import FastAPI, HTTPException, Response, status

from ...nats.history import read_parts

log = logging.getLogger("volrix.history.read")

JSON = "application/json"
READ_WAIT = 60.0
QUICK_WAIT = 5.0
UNREACHABLE = "The history service isn't reachable. It may be restarting; try again in a moment."


async def ask(app: FastAPI, view: str, args: dict[str, Any], wait: float = READ_WAIT) -> bytes:
    found = await read_parts(getattr(app.state, "messaging", None), {"view": view, "args": args}, wait)
    if found is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNREACHABLE)
    head, body = found
    if not head.get("ok"):
        code = head.get("status")
        raise HTTPException(
            code if isinstance(code, int) and 400 <= code < 600 else status.HTTP_503_SERVICE_UNAVAILABLE,
            str(head.get("error") or UNREACHABLE),
        )
    try:
        return await asyncio.to_thread(zlib.decompress, body)
    except zlib.error:
        log.warning("The history service sent a reply that couldn't be read (%s)", view)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNREACHABLE) from None


async def data(app: FastAPI, view: str, args: dict[str, Any], wait: float = READ_WAIT) -> dict[str, Any]:
    raw = await ask(app, view, args, wait)
    return await asyncio.to_thread(json.loads, raw) if len(raw) > 1_000_000 else json.loads(raw)


async def response(app: FastAPI, view: str, args: dict[str, Any], wait: float = READ_WAIT) -> Response:
    return Response(await ask(app, view, args, wait), media_type=JSON)


async def quietly(
    app: FastAPI, view: str, args: dict[str, Any], wait: float = QUICK_WAIT
) -> dict[str, Any] | None:
    try:
        return await data(app, view, args, wait)
    except HTTPException as exc:
        log.warning("History read %s failed: %s", view, exc.detail)
        return None
