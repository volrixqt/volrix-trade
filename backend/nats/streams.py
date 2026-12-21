from __future__ import annotations

from fastapi import Request

from core.messaging.messaging import STREAMS_UPDATED

from ..database.session import utcnow


async def streams_changed(request: Request) -> None:
    await request.app.state.messaging.publish(STREAMS_UPDATED, {"at": utcnow().isoformat()})
