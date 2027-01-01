from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategy_pnl", sa.Column("day_booked", sa.Float(), nullable=True))
    op.add_column("strategy_pnl", sa.Column("day_open", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("strategy_pnl", "day_open")
    op.drop_column("strategy_pnl", "day_booked")
