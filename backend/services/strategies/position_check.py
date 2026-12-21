from __future__ import annotations

from typing import Any

from fastapi import Request

from core.messaging.messaging import SETTINGS_UPDATED
from core.trading.position_check import KEY, PositionCheck, check, load

from ...database.session import Db, ReadSessionLocal, utcnow
from ...database.updates import load_setting, save_setting
from ...exceptions.errors import FieldErrors
from ...schemas.position_check import PositionCheckIn
from ..updates import post_update

LABELS = {
    "enabled": "Check positions at the broker",
    "every_seconds": "Check every (s)",
    "reads": "Differing reads before an alert",
    "settle_seconds": "Wait after one of our fills (s)",
    "max_age_seconds": "Reuse a positions read up to (s)",
    "unreadable_reads": "Warn when an account can't be read for (reads in a row)",
}


def _shown(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


async def position_check() -> PositionCheck:
    async with ReadSessionLocal() as db:
        value = load(await load_setting(db, KEY))
    return value


async def read_position_check(db: Db) -> dict[str, Any]:
    value = load(await load_setting(db, KEY))
    await db.commit()
    return value.to_dict()


async def save_position_check(body: PositionCheckIn, request: Request, db: Db) -> dict[str, Any]:
    current = load(await load_setting(db, KEY))
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    updated, errors = check(changes, current)
    if errors:
        raise FieldErrors(errors)
    before, after = current.to_dict(), updated.to_dict()
    changed = [
        f"{LABELS[k]}: {_shown(before[k])} → {_shown(after[k])}" for k in after if before[k] != after[k]
    ]
    if changed:
        await save_setting(db, KEY, after)
        await post_update(
            db,
            level="info",
            category="strategies",
            title="Position check settings changed",
            message="\n".join(changed),
        )
    await db.commit()
    if changed:
        await request.app.state.messaging.publish(SETTINGS_UPDATED, {"key": KEY, "at": utcnow().isoformat()})
    return after
