from __future__ import annotations

from typing import Any

from fastapi import Request

from core.messaging.messaging import SCHEDULER_STATUS


async def scheduler_status(request: Request) -> dict[str, Any] | None:
    return await request.app.state.messaging.request(SCHEDULER_STATUS, {}, wait=1.5)
