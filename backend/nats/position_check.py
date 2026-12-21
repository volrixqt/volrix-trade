from __future__ import annotations

import logging

from core.messaging.messaging import POSITION_CHECK_SETTINGS, encode
from core.security.signing import require

from ..services.strategies.position_check import position_check

log = logging.getLogger("volrix.position_check")


async def serve(nc) -> None:
    async def on_settings(message) -> None:
        try:
            reply = {"ok": True, "settings": (await position_check()).to_dict()}
        except Exception as exc:
            log.exception("Couldn't read the position check settings")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    await nc.subscribe(POSITION_CHECK_SETTINGS, cb=require(on_settings))
