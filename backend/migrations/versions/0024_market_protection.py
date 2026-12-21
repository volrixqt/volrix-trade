from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("reference_price", sa.String(24), nullable=True))
    op.add_column("orders", sa.Column("sent_order_type", sa.String(8), nullable=True))
    op.add_column("orders", sa.Column("sent_price", sa.String(24), nullable=True))
    op.add_column("orders", sa.Column("protection", sa.String(8), nullable=True))
    op.add_column("child_orders", sa.Column("protection", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("child_orders", "protection")
    op.drop_column("orders", "protection")
    op.drop_column("orders", "sent_price")
    op.drop_column("orders", "sent_order_type")
    op.drop_column("orders", "reference_price")
