from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class StaticIp(Base):
    __tablename__ = "static_ips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    type: Mapped[str] = mapped_column(String(8))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str | None] = mapped_column(String(255))
    password: Mapped[str | None] = mapped_column(Text)
    token: Mapped[str | None] = mapped_column(Text)
    exit_ip: Mapped[str | None] = mapped_column(String(45))
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class BrokerAccount(Base):
    __tablename__ = "broker_accounts"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker: Mapped[str] = mapped_column(String(32))
    label: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    static_ip_id: Mapped[int | None] = mapped_column(
        ForeignKey("static_ips.id", ondelete="RESTRICT", name="fk_broker_accounts_static_ip_id"), index=True
    )
    auto_login_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_login_time: Mapped[str] = mapped_column(String(5), default="08:30")
    auto_login_last_date: Mapped[date | None] = mapped_column(Date)
    auto_login_last_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    auto_login_last_status: Mapped[str | None] = mapped_column(String(16))
    auto_login_last_message: Mapped[str | None] = mapped_column(Text)
    credentials: Mapped[str] = mapped_column(Text)
    session: Mapped[str | None] = mapped_column(Text)
    session_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    broker_client_id: Mapped[str | None] = mapped_column(String(64))
    broker_user_name: Mapped[str | None] = mapped_column(String(120))
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class BrokerLoginState(Base):
    __tablename__ = "broker_login_states"

    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("broker_accounts.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
