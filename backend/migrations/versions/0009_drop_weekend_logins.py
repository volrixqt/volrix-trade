from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("broker_accounts") as batch:
        batch.drop_column("auto_login_weekends")


def downgrade() -> None:
    with op.batch_alter_table("broker_accounts") as batch:
        batch.add_column(
            sa.Column("auto_login_weekends", sa.Boolean(), nullable=False, server_default=sa.false())
        )
