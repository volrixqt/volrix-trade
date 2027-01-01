from datetime import date, datetime

from sqlalchemy import JSON, Date, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class StrategyPnl(Base):
    __tablename__ = "strategy_pnl"
    __table_args__ = (
        UniqueConstraint("strategy_id", "account_id", "currency", "minute", name="uq_strategy_pnl_minute"),
        Index("ix_strategy_pnl_day", "strategy_id", "day", "minute"),
        Index("ix_strategy_pnl_date", "day"),
        Index("ix_strategy_pnl_account_day", "account_id", "currency", "day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(Integer)
    account_id: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    day: Mapped[date] = mapped_column(Date)
    minute: Mapped[datetime] = mapped_column(UTCDateTime())
    booked: Mapped[float] = mapped_column(Float, default=0.0)
    open: Mapped[float | None] = mapped_column(Float)
    total: Mapped[float | None] = mapped_column(Float)
    held: Mapped[float] = mapped_column(Float, default=0.0)
    open_legs: Mapped[int] = mapped_column(Integer, default=0)
    # The part of booked and open made that day. Empty while it isn't known, and in older rows.
    day_booked: Mapped[float | None] = mapped_column(Float)
    day_open: Mapped[float | None] = mapped_column(Float)


class StrategyTrade(Base):
    __tablename__ = "strategy_trades"
    __table_args__ = (
        UniqueConstraint("leg_uid", "account_id", name="uq_strategy_trades_leg_account"),
        Index("ix_strategy_trades_strategy", "strategy_id", "exit_date"),
        Index("ix_strategy_trades_account", "account_id", "exit_date"),
        Index("ix_strategy_trades_date", "exit_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    leg_uid: Mapped[str] = mapped_column(String(16))
    leg_version: Mapped[int] = mapped_column(Integer, default=0)
    account_id: Mapped[int] = mapped_column(Integer)
    strategy_id: Mapped[int] = mapped_column(Integer)
    strategy_name: Mapped[str] = mapped_column(String(80), default="")
    run_id: Mapped[str | None] = mapped_column(String(16))
    leg_id: Mapped[str] = mapped_column(String(80), default="")
    leg_name: Mapped[str | None] = mapped_column(String(120))
    cycle: Mapped[int] = mapped_column(Integer, default=1)
    mode: Mapped[str] = mapped_column(String(8))
    broker: Mapped[str | None] = mapped_column(String(32))
    instrument: Mapped[str] = mapped_column(String(40))
    exchange: Mapped[str] = mapped_column(String(16))
    symbol: Mapped[str | None] = mapped_column(String(64))
    display: Mapped[str | None] = mapped_column(String(120))
    segment: Mapped[str | None] = mapped_column(String(8))
    option_type: Mapped[str | None] = mapped_column(String(4))
    strike: Mapped[float | None] = mapped_column(Float)
    expiry: Mapped[date | None] = mapped_column(Date)
    product: Mapped[str | None] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(3))
    side: Mapped[str] = mapped_column(String(4))
    lots: Mapped[float] = mapped_column(Float)
    lot_size: Mapped[float] = mapped_column(Float)
    qty: Mapped[float] = mapped_column(Float)
    entry_at: Mapped[datetime] = mapped_column(UTCDateTime())
    exit_at: Mapped[datetime] = mapped_column(UTCDateTime())
    entry_date: Mapped[date] = mapped_column(Date)
    exit_date: Mapped[date] = mapped_column(Date)
    entry_price: Mapped[float] = mapped_column(Float)
    exit_price: Mapped[float] = mapped_column(Float)
    entry_reference: Mapped[float | None] = mapped_column(Float)
    exit_reference: Mapped[float | None] = mapped_column(Float)
    gross_pnl: Mapped[float] = mapped_column(Float)
    transaction_cost: Mapped[float] = mapped_column(Float, default=0.0)
    brokerage: Mapped[float] = mapped_column(Float, default=0.0)
    brokerage_gst: Mapped[float] = mapped_column(Float, default=0.0)
    net_pnl: Mapped[float] = mapped_column(Float)
    charges: Mapped[dict] = mapped_column(JSON, default=dict)
    orders: Mapped[int] = mapped_column(Integer, default=0)
    exit_reason: Mapped[str | None] = mapped_column(String(16))
    exit_remark: Mapped[str | None] = mapped_column(Text)
    tag: Mapped[str | None] = mapped_column(String(80))
    intents: Mapped[list] = mapped_column(JSON, default=list)
    recon_status: Mapped[str] = mapped_column(String(12), default="unchecked")
    recon: Mapped[dict] = mapped_column(JSON, default=dict)
    built_at: Mapped[datetime] = mapped_column(UTCDateTime())
