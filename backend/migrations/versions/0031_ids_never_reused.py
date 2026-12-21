import secrets
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTOINCREMENT = {"sqlite_autoincrement": True}
STRATEGY_TRACES = (
    ("strategy_accounts", "strategy_id"),
    ("strategy_runs", "strategy_id"),
    ("strategy_logs", "strategy_id"),
    ("strategy_day_overrides", "strategy_id"),
    ("strategy_pnl", "strategy_id"),
    ("strategy_trades", "strategy_id"),
    ("volrix_imports", "strategy_id"),
    ("legs", "strategy_id"),
    ("leg_events", "strategy_id"),
    ("orders", "strategy_id"),
    ("trades", "strategy_id"),
)
ACCOUNT_TRACES = (
    ("broker_login_states", "account_id"),
    ("test_orders", "account_id"),
    ("orders", "account_id"),
    ("trades", "account_id"),
    ("paper_orders", "account_id"),
    ("updates", "account_id"),
    ("strategy_accounts", "account_id"),
    ("strategy_pnl", "account_id"),
    ("strategy_trades", "account_id"),
    ("stream_selection_accounts", "account_id"),
)
STRATEGY_KEYS = ("strategy:",)
ACCOUNT_KEYS = ("login:", "engine:", "positions:")


def _tables(db) -> set[str]:
    return set(db.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'table'")).scalars())


def _columns(db, table: str) -> set[str]:
    return {row[1] for row in db.execute(sa.text(f"PRAGMA table_info({table})")).all()}


def _highest(db, table: str, column: str) -> int:
    found = db.execute(sa.text(f"SELECT MAX(CAST({column} AS INTEGER)) FROM {table}")).scalar()
    return int(found or 0)


def _highest_in_keys(db, prefixes: tuple[str, ...]) -> int:
    best = 0
    for prefix in prefixes:
        found = db.execute(
            sa.text(
                "SELECT MAX(CAST(substr(dedupe_key, :start) AS INTEGER)) FROM updates"
                " WHERE substr(dedupe_key, 1, :length) = :prefix"
            ),
            {"start": len(prefix) + 1, "length": len(prefix), "prefix": prefix},
        ).scalar()
        best = max(best, int(found or 0))
    return best


def _highest_used(db, table: str, traces, prefixes: tuple[str, ...]) -> int:
    tables = _tables(db)
    best = _highest(db, table, "id")
    for other, column in traces:
        if other in tables and column in _columns(db, other):
            best = max(best, _highest(db, other, column))
    if "updates" in tables:
        best = max(best, _highest_in_keys(db, prefixes))
    return best


def _seed_sequence(db, table: str, highest: int) -> None:
    current = db.execute(
        sa.text("SELECT seq FROM sqlite_sequence WHERE name = :name"), {"name": table}
    ).scalar()
    value = max(int(current or 0), highest)
    db.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = :name"), {"name": table})
    if value > 0:
        db.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:name, :seq)"),
            {"name": table, "seq": value},
        )


def upgrade() -> None:
    db = op.get_bind()
    strategies_used = _highest_used(db, "strategies", STRATEGY_TRACES, STRATEGY_KEYS)
    accounts_used = _highest_used(db, "broker_accounts", ACCOUNT_TRACES, ACCOUNT_KEYS)
    with op.batch_alter_table("broker_accounts", recreate="always", table_kwargs=AUTOINCREMENT):
        pass
    with op.batch_alter_table("strategies", recreate="always", table_kwargs=AUTOINCREMENT) as batch:
        batch.add_column(sa.Column("uid", sa.String(32), nullable=True))
    for (strategy_id,) in db.execute(sa.text("SELECT id FROM strategies")).all():
        db.execute(
            sa.text("UPDATE strategies SET uid = :uid WHERE id = :id"),
            {"uid": secrets.token_hex(8), "id": strategy_id},
        )
    with op.batch_alter_table("strategies", recreate="always", table_kwargs=AUTOINCREMENT) as batch:
        batch.alter_column("uid", existing_type=sa.String(32), nullable=False)
        batch.create_unique_constraint("uq_strategies_uid", ["uid"])
    _seed_sequence(db, "broker_accounts", accounts_used)
    _seed_sequence(db, "strategies", strategies_used)


def downgrade() -> None:
    with op.batch_alter_table("strategies", recreate="always") as batch:
        batch.drop_constraint("uq_strategies_uid", type_="unique")
        batch.drop_column("uid")
    with op.batch_alter_table("broker_accounts", recreate="always"):
        pass
