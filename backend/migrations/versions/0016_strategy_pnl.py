from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_pnl",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("strategy_id", sa.Integer, nullable=False),
        sa.Column("account_id", sa.Integer, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("minute", sa.DateTime(), nullable=False),
        sa.Column("booked", sa.Float, nullable=False),
        sa.Column("open", sa.Float, nullable=True),
        sa.Column("total", sa.Float, nullable=True),
        sa.Column("held", sa.Float, nullable=False),
        sa.Column("open_legs", sa.Integer, nullable=False),
        sa.UniqueConstraint("strategy_id", "account_id", "currency", "minute", name="uq_strategy_pnl_minute"),
    )
    op.create_index("ix_strategy_pnl_day", "strategy_pnl", ["strategy_id", "day", "minute"])
    op.create_index("ix_strategy_pnl_date", "strategy_pnl", ["day"])


def downgrade() -> None:
    op.drop_index("ix_strategy_pnl_date", table_name="strategy_pnl")
    op.drop_index("ix_strategy_pnl_day", table_name="strategy_pnl")
    op.drop_table("strategy_pnl")
