from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("intent_id", sa.String(64), nullable=False, unique=True),
        sa.Column("strategy_id", sa.String(64), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("broker_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("broker", sa.String(32), nullable=True),
        sa.Column("instrument", sa.String(40), nullable=False),
        sa.Column("instrument_name", sa.String(120), nullable=True),
        sa.Column("broker_symbol", sa.String(64), nullable=True),
        sa.Column("broker_token", sa.String(40), nullable=True),
        sa.Column("broker_exchange", sa.String(16), nullable=True),
        sa.Column("segment", sa.String(16), nullable=False),
        sa.Column("expiry", sa.Date(), nullable=True),
        sa.Column("lot_size", sa.Integer(), nullable=True),
        sa.Column("quantity_unit", sa.String(8), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("order_type", sa.String(8), nullable=False),
        sa.Column("product", sa.String(16), nullable=False),
        sa.Column("validity", sa.String(8), nullable=False),
        sa.Column("price", sa.String(24), nullable=True),
        sa.Column("trigger_price", sa.String(24), nullable=True),
        sa.Column("after_market", sa.Boolean(), nullable=False),
        sa.Column("max_child_qty", sa.Integer(), nullable=True),
        sa.Column("max_child", sa.Integer(), nullable=True),
        sa.Column("children_planned", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("final", sa.Boolean(), nullable=False),
        sa.Column("filled_qty", sa.Integer(), nullable=False),
        sa.Column("pending_qty", sa.Integer(), nullable=False),
        sa.Column("average_price", sa.String(24), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.create_index("ix_orders_account_date", "orders", ["account_id", "trade_date"])
    op.create_index("ix_orders_strategy_date", "orders", ["strategy_id", "trade_date"])
    op.create_index("ix_orders_date", "orders", ["trade_date"])
    op.create_index("ix_orders_open", "orders", ["final"])

    op.create_table(
        "child_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("client_id", sa.String(20), nullable=False, unique=True),
        sa.Column(
            "intent_id", sa.String(64), sa.ForeignKey("orders.intent_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("broker_quantity", sa.Integer(), nullable=False),
        sa.Column("order_type", sa.String(8), nullable=False),
        sa.Column("price", sa.String(24), nullable=True),
        sa.Column("trigger_price", sa.String(24), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("filled_qty", sa.Integer(), nullable=False),
        sa.Column("pending_qty", sa.Integer(), nullable=False),
        sa.Column("cancelled_qty", sa.Integer(), nullable=False),
        sa.Column("average_price", sa.String(24), nullable=True),
        sa.Column("broker_order_id", sa.String(64), nullable=True),
        sa.Column("exchange_order_id", sa.String(64), nullable=True),
        sa.Column("broker_status", sa.String(64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("modifications", sa.Integer(), nullable=False),
        sa.Column("placed_at", sa.DateTime(), nullable=True),
        sa.Column("exchange_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.create_index("ix_child_orders_intent", "child_orders", ["intent_id", "seq"])
    op.create_index("ix_child_orders_broker_order_id", "child_orders", ["broker_order_id"])

    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "intent_id", sa.String(64), sa.ForeignKey("orders.intent_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("client_id", sa.String(20), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(20), nullable=True),
        sa.Column("filled_qty", sa.Integer(), nullable=True),
        sa.Column("average_price", sa.String(24), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("ref", sa.String(120), nullable=False, unique=True),
        sa.Column("at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_order_events_intent", "order_events", ["intent_id", "at"])

    op.create_table(
        "trades",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "intent_id", sa.String(64), sa.ForeignKey("orders.intent_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("client_id", sa.String(20), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("strategy_id", sa.String(64), nullable=True),
        sa.Column("instrument", sa.String(40), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.String(24), nullable=False),
        sa.Column("filled_after", sa.Integer(), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("client_id", "filled_after", name="uq_trades_fill"),
    )
    op.create_index("ix_trades_account_date", "trades", ["account_id", "trade_date"])
    op.create_index("ix_trades_strategy_date", "trades", ["strategy_id", "trade_date"])


def downgrade() -> None:
    op.drop_table("trades")
    op.drop_table("order_events")
    op.drop_table("child_orders")
    op.drop_table("orders")
