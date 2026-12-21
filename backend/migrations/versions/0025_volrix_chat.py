from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("volrix_accounts") as batch:
        batch.add_column(sa.Column("chat_mode", sa.String(8), nullable=False, server_default="off"))
        batch.add_column(sa.Column("chat_stop", sa.String(16), nullable=True))
        batch.add_column(sa.Column("chat_note", sa.Text(), nullable=True))
        batch.add_column(sa.Column("chat_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("chat_setup_url", sa.String(500), nullable=True))
    op.create_table(
        "volrix_chat_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey(
                "volrix_accounts.id", ondelete="SET NULL", name="fk_volrix_chat_actions_account_id"
            ),
            nullable=True,
        ),
        sa.Column("email", sa.String(320), nullable=False, server_default=""),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("method", sa.String(64), nullable=False),
        sa.Column("tool", sa.String(100), nullable=False, server_default=""),
        sa.Column("summary", sa.String(300), nullable=False, server_default=""),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("detail", sa.String(300), nullable=False, server_default=""),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_volrix_chat_actions_at", "volrix_chat_actions", ["at"])


def downgrade() -> None:
    op.drop_index("ix_volrix_chat_actions_at", table_name="volrix_chat_actions")
    op.drop_table("volrix_chat_actions")
    with op.batch_alter_table("volrix_accounts") as batch:
        batch.drop_column("chat_setup_url")
        batch.drop_column("chat_enabled")
        batch.drop_column("chat_note")
        batch.drop_column("chat_stop")
        batch.drop_column("chat_mode")
