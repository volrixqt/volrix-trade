from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stream_selections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("underlyings", sa.JSON(), nullable=False),
        sa.Column("all_underlyings", sa.Boolean(), nullable=False),
        sa.Column("universes", sa.JSON(), nullable=False),
        sa.Column("include_options", sa.Boolean(), nullable=False),
        sa.Column("option_expiry_rule", sa.String(24), nullable=False),
        sa.Column("option_expiry_count", sa.Integer(), nullable=False),
        sa.Column("include_futures", sa.Boolean(), nullable=False),
        sa.Column("future_expiry_rule", sa.String(24), nullable=False),
        sa.Column("future_expiry_count", sa.Integer(), nullable=False),
        sa.Column("strikes", sa.Integer(), nullable=False),
        sa.Column("include_underlying", sa.Boolean(), nullable=False),
        sa.Column(
            "backup_account_id",
            sa.Integer(),
            sa.ForeignKey("broker_accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "stream_selection_accounts",
        sa.Column(
            "selection_id",
            sa.Integer(),
            sa.ForeignKey("stream_selections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("broker_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_table(
        "stream_universes",
        sa.Column("key", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("source", sa.String(300), nullable=True),
        sa.Column("symbols", sa.JSON(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("stream_universes")
    op.drop_table("stream_selection_accounts")
    op.drop_table("stream_selections")
