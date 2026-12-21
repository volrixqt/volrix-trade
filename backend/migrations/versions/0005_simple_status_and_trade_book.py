from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIMPLE = """
    CASE status
        WHEN 'FILLED' THEN 'EXECUTED'
        WHEN 'OPEN' THEN 'PENDING'
        WHEN 'TRIGGER_PENDING' THEN 'PENDING'
        WHEN 'PARTIALLY_FILLED' THEN 'PENDING'
        WHEN 'EXPIRED' THEN 'CANCELLED'
        ELSE status
    END
"""
OLD = "('FILLED', 'OPEN', 'TRIGGER_PENDING', 'PARTIALLY_FILLED', 'EXPIRED')"


def upgrade() -> None:
    op.add_column("orders", sa.Column("broker_status", sa.String(64), nullable=True))
    op.add_column("order_events", sa.Column("broker_status", sa.String(64), nullable=True))

    op.execute("UPDATE child_orders SET reason = COALESCE(reason, 'Expired') WHERE status = 'EXPIRED'")
    op.execute(f"UPDATE child_orders SET status = {SIMPLE} WHERE status IN {OLD}")
    op.execute(
        """
        UPDATE orders SET status = CASE
            WHEN EXISTS (SELECT 1 FROM child_orders c
                         WHERE c.intent_id = orders.intent_id AND c.status = 'REJECTED')
            THEN 'REJECTED' ELSE 'CANCELLED' END
        WHERE status = 'PARTIALLY_FILLED' AND final
        """
    )
    op.execute(f"UPDATE orders SET status = {SIMPLE} WHERE status IN {OLD}")
    op.execute(
        """
        UPDATE orders SET broker_status = (
            SELECT substr(replace(group_concat(DISTINCT c.broker_status), ',', ', '), 1, 64)
            FROM child_orders c WHERE c.intent_id = orders.intent_id
        )
        """
    )
    op.execute(
        """
        UPDATE order_events SET status = (
            SELECT o.status FROM orders o WHERE o.intent_id = order_events.intent_id
        )
        WHERE kind = 'status' AND client_id IS NULL AND status = 'PARTIALLY_FILLED'
          AND EXISTS (SELECT 1 FROM orders o WHERE o.intent_id = order_events.intent_id AND o.final)
          AND id = (SELECT MAX(e.id) FROM order_events e
                    WHERE e.intent_id = order_events.intent_id
                      AND e.kind = 'status' AND e.client_id IS NULL)
        """
    )
    op.execute(f"UPDATE order_events SET status = {SIMPLE} WHERE kind = 'status' AND status IN {OLD}")

    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("trade_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("broker_order_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("exchange_order_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("broker_quantity", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE trades SET
            trade_id = 'fill-' || filled_after,
            broker_quantity = quantity * COALESCE(
                (SELECT o.multiplier FROM orders o WHERE o.intent_id = trades.intent_id), 1),
            broker_order_id = (SELECT c.broker_order_id FROM child_orders c
                               WHERE c.client_id = trades.client_id),
            exchange_order_id = (SELECT c.exchange_order_id FROM child_orders c
                                 WHERE c.client_id = trades.client_id)
        """
    )
    with op.batch_alter_table("trades") as batch:
        batch.alter_column("trade_id", existing_type=sa.String(64), nullable=False)
        batch.alter_column("broker_quantity", existing_type=sa.Integer(), nullable=False)
        batch.drop_constraint("uq_trades_fill", type_="unique")
        batch.drop_column("filled_after")
        batch.create_unique_constraint("uq_trades_trade_id", ["client_id", "trade_id"])
    op.create_index("ix_trades_intent", "trades", ["intent_id"])


def downgrade() -> None:
    op.drop_index("ix_trades_intent", table_name="trades")
    with op.batch_alter_table("trades") as batch:
        batch.add_column(sa.Column("filled_after", sa.Integer(), nullable=True))
    op.execute("UPDATE trades SET filled_after = id")
    with op.batch_alter_table("trades") as batch:
        batch.alter_column("filled_after", existing_type=sa.Integer(), nullable=False)
        batch.drop_constraint("uq_trades_trade_id", type_="unique")
        batch.drop_column("broker_quantity")
        batch.drop_column("exchange_order_id")
        batch.drop_column("broker_order_id")
        batch.drop_column("trade_id")
        batch.create_unique_constraint("uq_trades_fill", ["client_id", "filled_after"])
    for table in ("orders", "child_orders", "order_events"):
        op.execute(f"UPDATE {table} SET status = 'FILLED' WHERE status = 'EXECUTED'")
    op.execute(
        "UPDATE child_orders SET status = 'OPEN' WHERE status = 'PENDING' AND broker_order_id IS NOT NULL"
    )
    op.drop_column("order_events", "broker_status")
    op.drop_column("orders", "broker_status")
