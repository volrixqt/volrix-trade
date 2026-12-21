from __future__ import annotations

from typing import Any

from fastapi import Request

from core.marketdata.reads import decode_part
from core.messaging.messaging import HISTORY_READ, HISTORY_READ_PART, encode
from core.security import signing


async def _ask(request: Request, subject: str, payload: dict, wait: float) -> dict | None:
    return await request.app.state.messaging.request(subject, payload, wait=wait)


async def read_parts(messaging, payload: dict[str, Any], wait: float) -> tuple[dict[str, Any], bytes] | None:
    if messaging is None or not messaging.connected:
        return None
    try:
        reply = await signing.request(messaging.nc, HISTORY_READ, encode(payload), wait=wait)
        head, body = decode_part(reply.data)
        parts = [body]
        for index in range(1, int(head.get("parts") or 1) if head.get("ok") else 1):
            more = await signing.request(
                messaging.nc, HISTORY_READ_PART, encode({"id": head.get("id"), "part": index}), wait=wait
            )
            found, piece = decode_part(more.data)
            if not found.get("ok"):
                return found, b""
            parts.append(piece)
    except Exception:
        return None
    return head, b"".join(parts)
