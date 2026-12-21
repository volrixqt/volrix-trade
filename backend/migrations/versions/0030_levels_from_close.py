import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "strategy"
NEW = "close"


def _json(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, str) else value


def _dump(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _rename(db, table: str, key: str, column: str, inner: bool, old: str, new: str) -> None:
    for row_key, value in db.execute(sa.text(f"SELECT {key}, {column} FROM {table}")).all():
        data = _json(value)
        if not isinstance(data, dict):
            continue
        execution = data.get("execution") if inner else data
        if not isinstance(execution, dict) or execution.get("levels_from") != old:
            continue
        execution["levels_from"] = new
        db.execute(
            sa.text(f"UPDATE {table} SET {column} = :value WHERE {key} = :key"),
            {"value": _dump(data), "key": row_key},
        )


def upgrade() -> None:
    db = op.get_bind()
    _rename(db, "strategies", "id", "execution", False, OLD, NEW)
    _rename(db, "legs", "uid", "snapshot", True, OLD, NEW)


def downgrade() -> None:
    db = op.get_bind()
    _rename(db, "strategies", "id", "execution", False, NEW, OLD)
    _rename(db, "legs", "uid", "snapshot", True, NEW, OLD)
