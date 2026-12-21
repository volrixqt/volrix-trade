from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "contract_overrides",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("segment", sa.String(16), nullable=False),
        sa.Column("underlying", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(3), nullable=True),
        sa.Column("expiry", sa.Date, nullable=False),
        sa.Column("onward", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("lot_size", sa.Integer, nullable=True),
        sa.Column("max_order_qty", sa.Integer, nullable=True),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("contract_overrides")
