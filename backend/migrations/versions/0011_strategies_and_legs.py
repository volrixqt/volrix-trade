from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("class_name", sa.String(120), nullable=True),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("execution", sa.JSON(), nullable=False),
        sa.Column("desired_state", sa.String(10), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("state_message", sa.Text(), nullable=True),
        sa.Column("run_id", sa.String(16), nullable=True),
        sa.Column("last_candle", sa.String(40), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("stopped_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "strategy_accounts",
        sa.Column(
            "strategy_id",
            sa.Integer(),
            sa.ForeignKey("strategies.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("broker_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_table(
        "strategy_runs",
        sa.Column("run_id", sa.String(16), primary_key=True),
        sa.Column(
            "strategy_id",
            sa.Integer(),
            sa.ForeignKey("strategies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("code_sha", sa.String(64), nullable=False),
    )
    op.create_index("ix_strategy_runs_strategy", "strategy_runs", ["strategy_id", "started_at"])
    op.create_table(
        "strategy_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("strategy_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(16), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
    )
    op.create_index("ix_strategy_logs_strategy", "strategy_logs", ["strategy_id", "id"])
    op.create_table(
        "legs",
        sa.Column("uid", sa.String(16), primary_key=True),
        sa.Column("strategy_id", sa.String(32), nullable=False),
        sa.Column("run_id", sa.String(16), nullable=True),
        sa.Column("leg_id", sa.String(80), nullable=False),
        sa.Column("cycle", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=True),
        sa.Column("instrument", sa.String(40), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=True),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("state", sa.String(8), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("final", sa.Boolean(), nullable=False),
        sa.Column("attention", sa.Boolean(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_legs_strategy_date", "legs", ["strategy_id", "trade_date"])
    op.create_index("ix_legs_strategy_final", "legs", ["strategy_id", "final"])
    op.create_index("ix_legs_final", "legs", ["final"])
    op.create_index("ix_legs_date", "legs", ["trade_date"])
    op.create_table(
        "leg_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uid", sa.String(16), nullable=False),
        sa.Column("strategy_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("ref", sa.String(40), nullable=False, unique=True),
    )
    op.create_index("ix_leg_events_uid", "leg_events", ["uid", "at"])
    op.create_index("ix_leg_events_strategy", "leg_events", ["strategy_id"])


def downgrade() -> None:
    op.drop_table("leg_events")
    op.drop_table("legs")
    op.drop_table("strategy_logs")
    op.drop_table("strategy_runs")
    op.drop_table("strategy_accounts")
    op.drop_table("strategies")
