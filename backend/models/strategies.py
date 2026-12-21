import secrets
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


def new_strategy_uid() -> str:
    return secrets.token_hex(8)


class Strategy(Base):
    __tablename__ = "strategies"
    __table_args__ = (UniqueConstraint("uid", name="uq_strategies_uid"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(32), default=new_strategy_uid)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    code: Mapped[str] = mapped_column(Text)
    class_name: Mapped[str | None] = mapped_column(String(120))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    execution: Mapped[dict] = mapped_column(JSON, default=dict)
    desired_state: Mapped[str] = mapped_column(String(10), default="stopped")
    state: Mapped[str] = mapped_column(String(16), default="stopped")
    state_message: Mapped[str | None] = mapped_column(Text)
    entries_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    autorun: Mapped[bool] = mapped_column(Boolean, default=True)
    run_id: Mapped[str | None] = mapped_column(String(16))
    last_candle: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    stopped_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class StrategyAccount(Base):
    __tablename__ = "strategy_accounts"

    strategy_id: Mapped[int] = mapped_column(
        ForeignKey("strategies.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    multiplier: Mapped[int] = mapped_column(Integer, default=1)
    leverage: Mapped[str | None] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class StrategyRun(Base):
    __tablename__ = "strategy_runs"
    __table_args__ = (Index("ix_strategy_runs_strategy", "strategy_id", "started_at"),)

    run_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    code_sha: Mapped[str] = mapped_column(String(64))


class StrategyLog(Base):
    __tablename__ = "strategy_logs"
    __table_args__ = (Index("ix_strategy_logs_strategy", "strategy_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str | None] = mapped_column(String(16))
    at: Mapped[datetime] = mapped_column(UTCDateTime())
    level: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)


class Leg(Base):
    __tablename__ = "legs"
    __table_args__ = (
        Index("ix_legs_strategy_date", "strategy_id", "trade_date"),
        Index("ix_legs_strategy_final", "strategy_id", "final"),
        Index("ix_legs_final", "final"),
        Index("ix_legs_date", "trade_date"),
    )

    uid: Mapped[str] = mapped_column(String(16), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(32))
    run_id: Mapped[str | None] = mapped_column(String(16))
    leg_id: Mapped[str] = mapped_column(String(80))
    cycle: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str | None] = mapped_column(String(120))
    instrument: Mapped[str] = mapped_column(String(40))
    symbol: Mapped[str | None] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(8))
    phase: Mapped[str] = mapped_column(String(16))
    final: Mapped[bool] = mapped_column(Boolean, default=False)
    attention: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    mode: Mapped[str] = mapped_column(String(8))
    trade_date: Mapped[date] = mapped_column(Date)
    opened_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    version: Mapped[int] = mapped_column(Integer, default=0)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class LegEvent(Base):
    __tablename__ = "leg_events"
    __table_args__ = (
        Index("ix_leg_events_uid", "uid", "at"),
        Index("ix_leg_events_strategy", "strategy_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(16))
    strategy_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(UTCDateTime())
    ref: Mapped[str] = mapped_column(String(40), unique=True)


class StrategyDayOverride(Base):
    __tablename__ = "strategy_day_overrides"
    __table_args__ = (UniqueConstraint("strategy_id", "day", name="uq_strategy_day_overrides_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    action: Mapped[str] = mapped_column(String(8))
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
