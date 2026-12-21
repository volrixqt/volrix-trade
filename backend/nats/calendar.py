from __future__ import annotations

from fastapi import Request

from core.messaging.messaging import CALENDAR_UPDATED

from ..database.session import utcnow


async def calendar_changed(request: Request, reason: str) -> None:
    await request.app.state.messaging.publish(
        CALENDAR_UPDATED, {"reason": reason, "at": utcnow().isoformat()}
    )
