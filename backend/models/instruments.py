from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..database.session import Base, UTCDateTime


class InstrumentSource(Base):
    __tablename__ = "instrument_sources"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    files_date: Mapped[date | None] = mapped_column(Date)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    row_count: Mapped[int | None] = mapped_column(Integer)
    source_rows: Mapped[int | None] = mapped_column(Integer)
    raw_bytes: Mapped[int | None] = mapped_column(BigInteger)
    gzip_bytes: Mapped[int | None] = mapped_column(BigInteger)
    parquet_bytes: Mapped[int | None] = mapped_column(BigInteger)
    new_count: Mapped[int | None] = mapped_column(Integer)
    expired_count: Mapped[int | None] = mapped_column(Integer)
    renamed_count: Mapped[int | None] = mapped_column(Integer)
    mismatch_count: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ContractOverride(Base):
    __tablename__ = "contract_overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment: Mapped[str] = mapped_column(String(16))
    underlying: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str | None] = mapped_column(String(3))
    expiry: Mapped[date] = mapped_column(Date)
    onward: Mapped[bool] = mapped_column(Boolean)
    lot_size: Mapped[int | None] = mapped_column(Integer)
    max_order_qty: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
