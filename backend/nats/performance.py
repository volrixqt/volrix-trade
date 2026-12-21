from __future__ import annotations

import logging
from typing import Any

from ..database.session import SessionLocal
from ..services.performance.build import build_trades

log = logging.getLogger("volrix.performance")


async def handle_job(app: Any, message: Any) -> None:
    try:
        async with SessionLocal() as db:
            result = await build_trades(db, app)
        log.info("Trade book built: %s", result.summary())
    except Exception:
        log.exception("Building the trade book failed")
    await message.ack()
