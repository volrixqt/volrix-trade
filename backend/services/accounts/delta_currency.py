from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ...database.updates import load_setting

FUNDS_KEY = "funds_display"


async def delta_currency(db: AsyncSession) -> str:
    """The currency the user chose for Delta Exchange amounts."""
    stored = (await load_setting(db, FUNDS_KEY)).get("delta_currency")
    return stored if stored in ("INR", "USD") else "INR"
