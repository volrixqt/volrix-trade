from __future__ import annotations

import logging

from core.system.process import UNSIGNED_MESSAGE, UNSIGNED_TITLE, warn_unsigned

from ...database.session import SessionLocal
from ..updates import post_update

log = logging.getLogger("volrix.system")

DEDUPE_KEY = "security:allow-unsigned"


async def announce() -> bool:
    if not warn_unsigned("backend"):
        return False
    try:
        async with SessionLocal() as db:
            await post_update(
                db,
                level="critical",
                category="system",
                title=UNSIGNED_TITLE,
                message=UNSIGNED_MESSAGE,
                dedupe_key=DEDUPE_KEY,
            )
            await db.commit()
    except Exception:
        log.exception("Couldn't post the update about unsigned messages")
    return True
