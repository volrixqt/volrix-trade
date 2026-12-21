from __future__ import annotations

import asyncio
import logging
from typing import Any

from core.messaging.messaging import TELEMETRY_COLLECT, decode, encode

from .counters import RECORDER, Recorder

log = logging.getLogger("volrix.telemetry")

COLLECT_WAIT = 1.5


def answer_collect(ask: dict[str, Any], service: str, recorder: Recorder) -> dict[str, Any]:
    recorder.set_enabled(ask.get("enabled") is True)
    before = ask.get("before")
    hours = recorder.take(before) if recorder.enabled and isinstance(before, int) else []
    return {"service": service, "hours": hours}


async def serve(nc: Any, service: str, recorder: Recorder = RECORDER) -> None:
    async def on_collect(message: Any) -> None:
        try:
            reply = answer_collect(decode(message.data), service, recorder)
        except Exception:
            reply = {"service": service, "hours": []}
        if not message.reply:
            return
        try:
            await message.respond(encode(reply))
        except Exception:
            pass

    await nc.subscribe(TELEMETRY_COLLECT, cb=on_collect)


async def collect(nc: Any, enabled: bool, before: int, wait: float = COLLECT_WAIT) -> list[dict[str, Any]]:
    if nc is None or not nc.is_connected:
        return []
    inbox = nc.new_inbox()
    sub = await nc.subscribe(inbox)
    replies: list[dict[str, Any]] = []
    try:
        await nc.publish(TELEMETRY_COLLECT, encode({"enabled": enabled, "before": before}), reply=inbox)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while (left := deadline - loop.time()) > 0:
            try:
                message = await sub.next_msg(timeout=left)
            except Exception:
                break
            replies.append(decode(message.data))
    finally:
        try:
            await sub.unsubscribe()
        except Exception:
            pass
    return replies
