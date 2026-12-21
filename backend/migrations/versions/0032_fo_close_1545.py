import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY = "market_hours"
SEGMENTS = ("NSE_FO", "BSE_FO")


def _move(value: str, old: str, new: str) -> str | None:
    try:
        saved = json.loads(value)
    except ValueError:
        return None
    if not isinstance(saved, dict):
        return None
    changed = False
    for segment in SEGMENTS:
        item = saved.get(segment)
        if not isinstance(item, dict) or item.get("pre_open"):
            continue
        sessions = item.get("sessions")
        if (
            isinstance(sessions, list)
            and len(sessions) == 1
            and isinstance(sessions[0], dict)
            and sessions[0].get("start") == "09:15"
            and sessions[0].get("end") == old
        ):
            sessions[0]["end"] = new
            changed = True
    return json.dumps(saved, separators=(",", ":")) if changed else None


def _run(old: str, new: str) -> None:
    db = op.get_bind()
    value = db.execute(sa.text("SELECT value FROM settings WHERE key = :key"), {"key": KEY}).scalar()
    if value is None:
        return
    moved = _move(value, old, new)
    if moved is None:
        return
    db.execute(
        sa.text("UPDATE settings SET value = :value, updated_at = :now WHERE key = :key"),
        {"value": moved, "now": datetime.now(UTC).replace(tzinfo=None), "key": KEY},
    )


def upgrade() -> None:
    _run("15:40", "15:45")


def downgrade() -> None:
    _run("15:45", "15:40")
