from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class TestOrder(Base):
    __tablename__ = "test_orders"
    __test__ = False

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("broker_accounts.id", ondelete="CASCADE"), index=True)
    broker_order_id: Mapped[str] = mapped_column(String(64))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    tag: Mapped[str] = mapped_column(String(20))
    exchange: Mapped[str] = mapped_column(String(8))
    symbol: Mapped[str] = mapped_column(String(40))
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[str] = mapped_column(String(20))
    after_market: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(String(16))
    broker_status: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(Text)
    placed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_account_date", "account_id", "trade_date"),
        Index("ix_orders_strategy_date", "strategy_id", "trade_date"),
        Index("ix_orders_date", "trade_date"),
        Index("ix_orders_open", "final"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(64), unique=True)
    strategy_id: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    account_id: Mapped[int] = mapped_column(ForeignKey("broker_accounts.id", ondelete="CASCADE"))
    broker: Mapped[str | None] = mapped_column(String(32))
    instrument: Mapped[str] = mapped_column(String(40))
    instrument_name: Mapped[str | None] = mapped_column(String(120))
    broker_symbol: Mapped[str | None] = mapped_column(String(64))
    broker_token: Mapped[str | None] = mapped_column(String(40))
    broker_exchange: Mapped[str | None] = mapped_column(String(16))
    segment: Mapped[str] = mapped_column(String(16))
    expiry: Mapped[date | None] = mapped_column(Date)
    lot_size: Mapped[int | None] = mapped_column(Integer)
    quantity_unit: Mapped[str] = mapped_column(String(8))
    multiplier: Mapped[int] = mapped_column(Integer, default=1)
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[int] = mapped_column(Integer)
    order_type: Mapped[str] = mapped_column(String(8))
    product: Mapped[str] = mapped_column(String(16))
    validity: Mapped[str] = mapped_column(String(8))
    price: Mapped[str | None] = mapped_column(String(24))
    trigger_price: Mapped[str | None] = mapped_column(String(24))
    reference_price: Mapped[str | None] = mapped_column(String(24))
    sent_order_type: Mapped[str | None] = mapped_column(String(8))
    sent_price: Mapped[str | None] = mapped_column(String(24))
    protection: Mapped[str | None] = mapped_column(String(8))
    after_market: Mapped[bool] = mapped_column(Boolean)
    max_child_qty: Mapped[int | None] = mapped_column(Integer)
    leverage: Mapped[str | None] = mapped_column(String(16))
    max_child: Mapped[int | None] = mapped_column(Integer)
    children_planned: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20))
    final: Mapped[bool] = mapped_column(Boolean, default=False)
    filled_qty: Mapped[int] = mapped_column(Integer, default=0)
    pending_qty: Mapped[int] = mapped_column(Integer, default=0)
    average_price: Mapped[str | None] = mapped_column(String(24))
    broker_status: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[dict | None] = mapped_column(JSON)
    trade_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    version: Mapped[int] = mapped_column(Integer, default=0)


class ChildOrder(Base):
    __tablename__ = "child_orders"
    __table_args__ = (
        Index("ix_child_orders_intent", "intent_id", "seq"),
        Index("ix_child_orders_broker_order_id", "broker_order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[str] = mapped_column(String(20), unique=True)
    intent_id: Mapped[str] = mapped_column(ForeignKey("orders.intent_id", ondelete="CASCADE"))
    account_id: Mapped[int] = mapped_column(Integer)
    seq: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    broker_quantity: Mapped[int] = mapped_column(Integer)
    order_type: Mapped[str] = mapped_column(String(8))
    price: Mapped[str | None] = mapped_column(String(24))
    trigger_price: Mapped[str | None] = mapped_column(String(24))
    protection: Mapped[str | None] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20))
    filled_qty: Mapped[int] = mapped_column(Integer, default=0)
    pending_qty: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_qty: Mapped[int] = mapped_column(Integer, default=0)
    average_price: Mapped[str | None] = mapped_column(String(24))
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    broker_status: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[dict | None] = mapped_column(JSON)
    modifications: Mapped[int] = mapped_column(Integer, default=0)
    placed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    exchange_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    version: Mapped[int] = mapped_column(Integer, default=0)


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (Index("ix_order_events_intent", "intent_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[str] = mapped_column(ForeignKey("orders.intent_id", ondelete="CASCADE"))
    client_id: Mapped[str | None] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str | None] = mapped_column(String(20))
    broker_status: Mapped[str | None] = mapped_column(String(64))
    filled_qty: Mapped[int | None] = mapped_column(Integer)
    average_price: Mapped[str | None] = mapped_column(String(24))
    message: Mapped[str | None] = mapped_column(Text)
    ref: Mapped[str] = mapped_column(String(120), unique=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime())


class Trade(Base):
    __tablename__ = "trades"
    __table_args__ = (
        UniqueConstraint("client_id", "trade_id", name="uq_trades_trade_id"),
        Index("ix_trades_account_date", "account_id", "trade_date"),
        Index("ix_trades_strategy_date", "strategy_id", "trade_date"),
        Index("ix_trades_intent", "intent_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intent_id: Mapped[str] = mapped_column(ForeignKey("orders.intent_id", ondelete="CASCADE"))
    client_id: Mapped[str] = mapped_column(String(20))
    account_id: Mapped[int] = mapped_column(Integer)
    strategy_id: Mapped[str | None] = mapped_column(String(64))
    instrument: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(8))
    trade_id: Mapped[str] = mapped_column(String(64))
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)
    broker_quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[str] = mapped_column(String(24))
    trade_date: Mapped[date] = mapped_column(Date)
    at: Mapped[datetime] = mapped_column(UTCDateTime())


class PaperOrder(Base):
    __tablename__ = "paper_orders"
    __table_args__ = (
        UniqueConstraint("account_id", "client_id", name="uq_paper_orders_client"),
        Index("ix_paper_orders_account_status", "account_id", "status"),
        Index("ix_paper_orders_account_placed", "account_id", "placed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("broker_accounts.id", ondelete="CASCADE"))
    client_id: Mapped[str] = mapped_column(String(32))
    instrument: Mapped[str] = mapped_column(String(40))
    symbol: Mapped[str] = mapped_column(String(80))
    exchange: Mapped[str] = mapped_column(String(16))
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[int] = mapped_column(Integer)
    order_type: Mapped[str] = mapped_column(String(8))
    product: Mapped[str] = mapped_column(String(16))
    validity: Mapped[str] = mapped_column(String(8))
    after_market: Mapped[bool] = mapped_column(Boolean)
    price: Mapped[str | None] = mapped_column(String(24))
    trigger_price: Mapped[str | None] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    filled_qty: Mapped[int] = mapped_column(Integer, default=0)
    average_price: Mapped[str | None] = mapped_column(String(24))
    message: Mapped[str | None] = mapped_column(Text)
    session_date: Mapped[date | None] = mapped_column(Date)
    modifications: Mapped[int] = mapped_column(Integer, default=0)
    placed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    triggered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    filled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
