import asyncio
import logging
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import DateTime, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from ..config.settings import settings

log = logging.getLogger("volrix.db")

SLOW_LOCK_SECONDS = 1.0
LONG_LOCK_SECONDS = 10.0
READ_METHODS = frozenset({"GET", "HEAD"})
MCP_PATH = "/api/mcp"
READ_TOOL_CALL = "volrix.mcp_read_tool"
PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=30000",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-16384",
)
WRITE_PRAGMAS = (*PRAGMAS, "PRAGMA synchronous=FULL")
READ_PRAGMAS = (*PRAGMAS, "PRAGMA synchronous=NORMAL")


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetime; pass an aware UTC datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


engine = create_async_engine(settings.database_url())
read_engine = create_async_engine(settings.database_url())


def _configure(dbapi_connection, pragmas: tuple[str, ...]) -> None:
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    for pragma in pragmas:
        cursor.execute(pragma)
    cursor.close()


def _configure_connection(dbapi_connection, _record) -> None:
    _configure(dbapi_connection, WRITE_PRAGMAS)


def _configure_read_connection(dbapi_connection, _record) -> None:
    _configure(dbapi_connection, READ_PRAGMAS)


event.listen(engine.sync_engine, "connect", _configure_connection)
event.listen(read_engine.sync_engine, "connect", _configure_read_connection)


def _opener() -> tuple[str, str]:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    stack = task.get_stack(limit=40) if task is not None else []
    frames = [
        f"{frame.f_code.co_filename.split('/backend/', 1)[1]}:{frame.f_lineno} {frame.f_code.co_name}"
        for frame in stack
        if "/backend/" in frame.f_code.co_filename and "/database/session.py" not in frame.f_code.co_filename
    ]
    if frames:
        return " > ".join(frames[-3:]), " > ".join(frames)
    if task is None:
        return "no task", "no task"
    name = f"{task.get_name()} ({getattr(task.get_coro(), '__qualname__', '?')})"
    return name, name


@event.listens_for(engine.sync_engine, "begin")
def _begin(conn) -> None:
    started = time.monotonic()
    conn.exec_driver_sql("BEGIN IMMEDIATE")
    waited = time.monotonic() - started
    conn.info["lock_at"] = time.monotonic()
    conn.info["lock_by"], conn.info["lock_stack"] = _opener()
    if waited >= SLOW_LOCK_SECONDS:
        log.warning("Waited %.1f s for the database write lock: %s", waited, conn.info["lock_by"])


@event.listens_for(read_engine.sync_engine, "begin")
def _begin_read(conn) -> None:
    conn.exec_driver_sql("BEGIN")


def _released(conn) -> None:
    at = conn.info.pop("lock_at", None)
    by = conn.info.pop("lock_by", "")
    stack = conn.info.pop("lock_stack", by)
    if at is None:
        return
    held = time.monotonic() - at
    if held >= LONG_LOCK_SECONDS:
        log.warning("Held the database write lock %.1f s: %s", held, stack)
    elif held >= SLOW_LOCK_SECONDS:
        log.warning("Held the database write lock %.1f s: %s", held, by)


event.listen(engine.sync_engine, "commit", _released)
event.listen(engine.sync_engine, "rollback", _released)


SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
ReadSessionLocal = async_sessionmaker(read_engine, expire_on_commit=False)


def write_session(db: AsyncSession) -> AsyncSession:
    return AsyncSession(engine if db.bind is read_engine else db.bind, expire_on_commit=False)


def read_session(db: AsyncSession) -> AsyncSession:
    return AsyncSession(read_engine if db.bind is engine else db.bind, expire_on_commit=False)


def reads_only(request: Request) -> bool:
    if request.method in READ_METHODS:
        return True
    url = getattr(request, "url", None)
    if url is not None and url.path.rstrip("/") == MCP_PATH:
        return True
    return getattr(request, "scope", {}).get(READ_TOOL_CALL) is True


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    factory = ReadSessionLocal if reads_only(request) else SessionLocal
    async with factory() as session:
        yield session


Db = Annotated[AsyncSession, Depends(get_db)]
