from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "static_ips",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("type", sa.String(8), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column("password", sa.Text(), nullable=True),
        sa.Column("exit_ip", sa.String(45), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_static_ips_label", "static_ips", ["label"], unique=True)
    with op.batch_alter_table("broker_accounts") as batch:
        batch.add_column(sa.Column("static_ip_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_broker_accounts_static_ip_id", "static_ips", ["static_ip_id"], ["id"], ondelete="RESTRICT"
        )
        batch.create_index("ix_broker_accounts_static_ip_id", ["static_ip_id"])
        batch.drop_column("static_ip")


def downgrade() -> None:
    with op.batch_alter_table("broker_accounts") as batch:
        batch.add_column(sa.Column("static_ip", sa.String(45), nullable=True))
    op.execute(
        "UPDATE broker_accounts SET static_ip = "
        "(SELECT exit_ip FROM static_ips WHERE static_ips.id = broker_accounts.static_ip_id)"
    )
    with op.batch_alter_table("broker_accounts") as batch:
        batch.drop_index("ix_broker_accounts_static_ip_id")
        batch.drop_constraint("fk_broker_accounts_static_ip_id", type_="foreignkey")
        batch.drop_column("static_ip_id")
    op.drop_index("ix_static_ips_label", table_name="static_ips")
    op.drop_table("static_ips")
