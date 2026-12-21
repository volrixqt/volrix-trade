from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("stream_selections") as batch:
        batch.add_column(sa.Column("option_monthly_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("option_weekly_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("all_strikes", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "volrix_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sub", sa.String(64), nullable=False),
        sa.Column("email", sa.String(320), nullable=False, server_default=""),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("connection_id", sa.String(64), nullable=False),
        sa.Column("credentials", sa.Text(), nullable=False),
        sa.Column("refresh_expires_at", sa.DateTime(), nullable=True),
        sa.Column("connected_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
    )
    op.create_index("ix_volrix_accounts_sub", "volrix_accounts", ["sub"], unique=True)
    op.create_table(
        "volrix_imports",
        sa.Column(
            "strategy_id",
            sa.Integer(),
            sa.ForeignKey("strategies.id", ondelete="CASCADE", name="fk_volrix_imports_strategy_id"),
            primary_key=True,
        ),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("volrix_accounts.id", ondelete="SET NULL", name="fk_volrix_imports_account_id"),
            nullable=True,
        ),
        sa.Column("volrix_id", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("code_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("imported_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_volrix_imports_volrix_id", "volrix_imports", ["volrix_id"])
    op.create_table(
        "strategy_day_overrides",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "strategy_id",
            sa.Integer(),
            sa.ForeignKey("strategies.id", ondelete="CASCADE", name="fk_strategy_day_overrides_strategy_id"),
            nullable=False,
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("strategy_id", "day", name="uq_strategy_day_overrides_day"),
    )
    op.create_index("ix_strategy_day_overrides_strategy_id", "strategy_day_overrides", ["strategy_id"])


def downgrade() -> None:
    op.drop_index("ix_strategy_day_overrides_strategy_id", table_name="strategy_day_overrides")
    op.drop_table("strategy_day_overrides")
    op.drop_index("ix_volrix_imports_volrix_id", table_name="volrix_imports")
    op.drop_table("volrix_imports")
    op.drop_index("ix_volrix_accounts_sub", table_name="volrix_accounts")
    op.drop_table("volrix_accounts")
    with op.batch_alter_table("stream_selections") as batch:
        batch.drop_column("all_strikes")
        batch.drop_column("option_weekly_count")
        batch.drop_column("option_monthly_count")
