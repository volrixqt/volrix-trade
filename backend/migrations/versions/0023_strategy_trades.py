from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_trades",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("leg_uid", sa.String(16), nullable=False),
        sa.Column("leg_version", sa.Integer, nullable=False),
        sa.Column("account_id", sa.Integer, nullable=False),
        sa.Column("strategy_id", sa.Integer, nullable=False),
        sa.Column("strategy_name", sa.String(80), nullable=False),
        sa.Column("run_id", sa.String(16), nullable=True),
        sa.Column("leg_id", sa.String(80), nullable=False),
        sa.Column("leg_name", sa.String(120), nullable=True),
        sa.Column("cycle", sa.Integer, nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("broker", sa.String(32), nullable=True),
        sa.Column("instrument", sa.String(40), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=True),
        sa.Column("display", sa.String(120), nullable=True),
        sa.Column("segment", sa.String(8), nullable=True),
        sa.Column("option_type", sa.String(4), nullable=True),
        sa.Column("strike", sa.Float, nullable=True),
        sa.Column("expiry", sa.Date, nullable=True),
        sa.Column("product", sa.String(16), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("lots", sa.Float, nullable=False),
        sa.Column("lot_size", sa.Float, nullable=False),
        sa.Column("qty", sa.Float, nullable=False),
        sa.Column("entry_at", sa.DateTime(), nullable=False),
        sa.Column("exit_at", sa.DateTime(), nullable=False),
        sa.Column("entry_date", sa.Date, nullable=False),
        sa.Column("exit_date", sa.Date, nullable=False),
        sa.Column("entry_price", sa.Float, nullable=False),
        sa.Column("exit_price", sa.Float, nullable=False),
        sa.Column("entry_reference", sa.Float, nullable=True),
        sa.Column("exit_reference", sa.Float, nullable=True),
        sa.Column("gross_pnl", sa.Float, nullable=False),
        sa.Column("transaction_cost", sa.Float, nullable=False),
        sa.Column("brokerage", sa.Float, nullable=False),
        sa.Column("brokerage_gst", sa.Float, nullable=False),
        sa.Column("net_pnl", sa.Float, nullable=False),
        sa.Column("charges", sa.JSON, nullable=False),
        sa.Column("orders", sa.Integer, nullable=False),
        sa.Column("exit_reason", sa.String(16), nullable=True),
        sa.Column("exit_remark", sa.Text, nullable=True),
        sa.Column("tag", sa.String(80), nullable=True),
        sa.Column("intents", sa.JSON, nullable=False),
        sa.Column("recon_status", sa.String(12), nullable=False),
        sa.Column("recon", sa.JSON, nullable=False),
        sa.Column("built_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("leg_uid", "account_id", name="uq_strategy_trades_leg_account"),
    )
    op.create_index("ix_strategy_trades_strategy", "strategy_trades", ["strategy_id", "exit_date"])
    op.create_index("ix_strategy_trades_account", "strategy_trades", ["account_id", "exit_date"])
    op.create_index("ix_strategy_trades_date", "strategy_trades", ["exit_date"])


def downgrade() -> None:
    op.drop_index("ix_strategy_trades_date", table_name="strategy_trades")
    op.drop_index("ix_strategy_trades_account", table_name="strategy_trades")
    op.drop_index("ix_strategy_trades_strategy", table_name="strategy_trades")
    op.drop_table("strategy_trades")
