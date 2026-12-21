from __future__ import annotations

from fastapi import Request

from core.messaging.messaging import STREAM_INSTRUMENTS, STREAM_WATCH

STREAMED_QUERIES = ("_INDEX", "MCX_FO FUT", "PERP")
WATCH_WAIT = 1.0


async def _streamed(request: Request) -> list[dict] | None:
    messaging = request.app.state.messaging
    out: list[dict] = []
    for query in STREAMED_QUERIES:
        reply = await messaging.request(STREAM_INSTRUMENTS, {"q": query, "limit": 200}, wait=1.5)
        if not reply or not reply.get("ok"):
            return None
        out += [item for item in reply.get("instruments") or [] if isinstance(item, dict)]
    return out


async def watch_instruments(app, owner: str, keys: list[str]) -> bool:
    messaging = getattr(app.state, "messaging", None)
    if messaging is None:
        return False
    reply = await messaging.request(STREAM_WATCH, {"id": owner, "keys": keys}, wait=WATCH_WAIT)
    return bool(reply and reply.get("ok"))
