from __future__ import annotations

from sqlalchemy.exc import OperationalError

from .batches import consume


async def _consume(subscription, handle, what: str, signed: bool = False) -> None:
    await consume(subscription, handle, what, retry=(OperationalError,), retry_delay=10, signed=signed)
