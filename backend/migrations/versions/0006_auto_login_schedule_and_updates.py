from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("broker_accounts") as batch:
        batch.add_column(sa.Column("auto_login_time", sa.String(5), nullable=False, server_default="08:30"))
        batch.add_column(
            sa.Column("auto_login_weekends", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(sa.Column("auto_login_last_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("auto_login_last_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("auto_login_last_status", sa.String(16), nullable=True))
        batch.add_column(sa.Column("auto_login_last_message", sa.Text(), nullable=True))

    op.create_table(
        "updates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("broker_accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("intent_id", sa.String(64), nullable=True),
        sa.Column("dedupe_key", sa.String(160), nullable=True),
        sa.Column("repeats", sa.Integer(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("telegram_status", sa.String(10), nullable=True),
        sa.Column("telegram_sent_at", sa.DateTime(), nullable=True),
        sa.Column("telegram_error", sa.Text(), nullable=True),
    )
    op.create_index("ix_updates_created", "updates", ["created_at"])
    op.create_index("ix_updates_dedupe", "updates", ["dedupe_key", "created_at"])
    op.create_index("ix_updates_unread", "updates", ["read_at"])
    op.create_index("ix_updates_telegram", "updates", ["telegram_status"])

    op.create_table(
        "settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_table("updates")
    with op.batch_alter_table("broker_accounts") as batch:
        batch.drop_column("auto_login_last_message")
        batch.drop_column("auto_login_last_status")
        batch.drop_column("auto_login_last_at")
        batch.drop_column("auto_login_last_date")
        batch.drop_column("auto_login_weekends")
        batch.drop_column("auto_login_time")
