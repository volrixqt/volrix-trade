from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("error", sa.JSON, nullable=True))
    op.add_column("child_orders", sa.Column("error", sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("child_orders", "error")
    op.drop_column("orders", "error")
