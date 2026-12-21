from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class StreamSelection(Base):
    __tablename__ = "stream_selections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(20))
    position: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    underlyings: Mapped[list] = mapped_column(JSON, default=list)
    all_underlyings: Mapped[bool] = mapped_column(Boolean, default=False)
    universes: Mapped[list] = mapped_column(JSON, default=list)
    include_options: Mapped[bool] = mapped_column(Boolean, default=False)
    option_expiry_rule: Mapped[str] = mapped_column(String(24))
    option_expiry_count: Mapped[int] = mapped_column(Integer)
    option_monthly_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    option_weekly_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    include_futures: Mapped[bool] = mapped_column(Boolean, default=False)
    future_expiry_rule: Mapped[str] = mapped_column(String(24))
    future_expiry_count: Mapped[int] = mapped_column(Integer)
    strikes: Mapped[int] = mapped_column(Integer)
    all_strikes: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    include_underlying: Mapped[bool] = mapped_column(Boolean, default=True)
    backup_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="SET NULL")
    )
    hot_backup: Mapped[bool] = mapped_column(Boolean, default=True, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class StreamSelectionAccount(Base):
    __tablename__ = "stream_selection_accounts"

    selection_id: Mapped[int] = mapped_column(
        ForeignKey("stream_selections.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("broker_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer)


class StreamUniverse(Base):
    __tablename__ = "stream_universes"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(10))
    source: Mapped[str | None] = mapped_column(String(300))
    symbols: Mapped[list] = mapped_column(JSON, default=list)
    fetched_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
