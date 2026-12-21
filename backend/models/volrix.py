from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class VolrixAccount(Base):
    __tablename__ = "volrix_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sub: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(320), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    connection_id: Mapped[str] = mapped_column(String(64))
    credentials: Mapped[str] = mapped_column(Text)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    connected_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    chat_mode: Mapped[str] = mapped_column(String(8), default="off", server_default="off")
    chat_stop: Mapped[str | None] = mapped_column(String(16))
    chat_note: Mapped[str | None] = mapped_column(Text)
    chat_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    chat_setup_url: Mapped[str | None] = mapped_column(String(500))


class VolrixChatAction(Base):
    __tablename__ = "volrix_chat_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("volrix_accounts.id", ondelete="SET NULL"))
    email: Mapped[str] = mapped_column(String(320), default="")
    mode: Mapped[str] = mapped_column(String(8))
    method: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(100), default="")
    summary: Mapped[str] = mapped_column(String(300), default="")
    outcome: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str] = mapped_column(String(300), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)


class VolrixImport(Base):
    __tablename__ = "volrix_imports"

    strategy_id: Mapped[int] = mapped_column(
        ForeignKey("strategies.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int | None] = mapped_column(ForeignKey("volrix_accounts.id", ondelete="SET NULL"))
    volrix_id: Mapped[str] = mapped_column(String(64), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    code_sha256: Mapped[str] = mapped_column(String(64), default="")
    imported_at: Mapped[datetime] = mapped_column(UTCDateTime())
