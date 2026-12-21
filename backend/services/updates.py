from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi import Query
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as OrmSession

from core.security import text

from ..config.settings import settings
from ..database import updates as queries
from ..database.session import Db, utcnow
from ..database.updates import load_setting
from ..models import Update
from ..schemas.updates import (
    DEFAULT_TELEGRAM_LEVELS,
    LEVELS,
    MarkedRead,
    MarkRead,
    TelegramDelivery,
    UnreadCount,
    UpdateOut,
    UpdatePage,
)
from .accounts.redaction import account_secrets, scrub

log = logging.getLogger("volrix.updates")

LEVEL_RANK = {level: rank for rank, level in enumerate(LEVELS)}
CATEGORY = re.compile(r"[a-z][a-z0-9_]{0,19}")
DEFAULT_COOLDOWN = 600
TELEGRAM_KEY = "telegram"

_listeners: list[Callable[[], None]] = []


def on_posted(callback: Callable[[], None]) -> None:
    _listeners.append(callback)


@event.listens_for(OrmSession, "after_commit")
def _after_commit(session: OrmSession) -> None:
    if session.in_nested_transaction():
        return
    if session.info.pop("updates_posted", False):
        for callback in list(_listeners):
            try:
                callback()
            except Exception:
                log.exception("Update listener failed")


@event.listens_for(OrmSession, "after_rollback")
def _after_rollback(session: OrmSession) -> None:
    if session.in_nested_transaction():
        return
    session.info.pop("updates_posted", None)


def level_at_least(level: str, minimum: str) -> bool:
    return LEVEL_RANK.get(level, 0) >= LEVEL_RANK.get(minimum, 1)


def telegram_levels(config: dict[str, Any]) -> list[str]:
    chosen = config.get("levels")
    if isinstance(chosen, list):
        return [level for level in LEVELS if level in chosen]
    minimum = config.get("min_level")
    if minimum in LEVEL_RANK:
        return [level for level in LEVELS if level_at_least(level, minimum)]
    return list(DEFAULT_TELEGRAM_LEVELS)


async def _telegram_wants(db: AsyncSession, level: str) -> bool:
    config = await load_setting(db, TELEGRAM_KEY)
    if not config.get("enabled") or not config.get("bot_token") or not config.get("chat_id"):
        return False
    return level in telegram_levels(config)


def _clean_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text[:limit]


async def post_update(
    db: AsyncSession,
    *,
    level: str,
    category: str,
    title: str,
    message: str = "",
    account_id: int | None = None,
    intent_id: str | None = None,
    dedupe_key: str | None = None,
    cooldown: float = DEFAULT_COOLDOWN,
    at: datetime | None = None,
) -> Update | None:
    now = utcnow()
    created = min(at, now) if at is not None else now
    level = level if level in LEVEL_RANK else "info"
    category = category if CATEGORY.fullmatch(category or "") else "system"
    dedupe_key = _clean_text(dedupe_key, 160) or None
    if dedupe_key:
        existing = await queries.latest_with_key(db, dedupe_key, created - timedelta(seconds=cooldown))
        if existing is not None:
            existing.repeats = (existing.repeats or 0) + 1
            existing.last_seen_at = created
            return None
    if account_id is not None and await queries.account_by_id(db, account_id) is None:
        account_id = None
    hidden = await account_secrets(db, account_id)
    title, message = scrub(title, hidden), scrub(message, hidden)
    row = Update(
        created_at=created,
        level=level,
        category=category,
        title=_clean_text(title, 200) or "Update",
        message=_clean_text(message, 4000),
        account_id=account_id,
        intent_id=_clean_text(intent_id, 64) or None,
        dedupe_key=dedupe_key,
        repeats=0,
        telegram_status="pending" if await _telegram_wants(db, level) else None,
    )
    queries.add_update(db, row)
    await db.flush()
    db.sync_session.info["updates_posted"] = True
    log.info("Update [%s/%s] %s", level, category, row.title)
    return row


async def post_from_event(db: AsyncSession, payload: dict[str, Any]) -> Update | None:
    at = None
    if payload.get("at"):
        try:
            at = datetime.fromisoformat(str(payload["at"]))
        except ValueError:
            at = None
        if at is not None and at.tzinfo is None:
            at = None
    try:
        account_id = int(payload["account_id"]) if payload.get("account_id") is not None else None
    except (TypeError, ValueError):
        account_id = None
    try:
        cooldown = float(payload.get("cooldown") or DEFAULT_COOLDOWN)
    except (TypeError, ValueError):
        cooldown = DEFAULT_COOLDOWN
    return await post_update(
        db,
        level=str(payload.get("level") or "info"),
        category=str(payload.get("category") or "system"),
        title=str(payload.get("title") or ""),
        message=str(payload.get("message") or ""),
        account_id=account_id,
        intent_id=payload.get("intent_id"),
        dedupe_key=payload.get("dedupe_key"),
        cooldown=max(0.0, min(cooldown, 7 * 24 * 3600)),
        at=at,
    )


async def cleanup(db: AsyncSession, now: datetime | None = None, days: int | None = None) -> int:
    cutoff = (now or utcnow()) - timedelta(days=days or settings.updates_retention_days)
    result = await queries.delete_updates_before(db, cutoff)
    return result.rowcount or 0


UNSIGNED_CATEGORY = "strategies"
UNSIGNED_PREFIX = "Strategy service: "
DEFANGED = ("strategies", "legs")


def from_unsigned(payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "")
    return {
        **payload,
        "category": UNSIGNED_CATEGORY,
        "title": UNSIGNED_PREFIX + title.removeprefix(UNSIGNED_PREFIX),
        "account_id": None,
        "intent_id": None,
        "dedupe_key": f"unsigned:{payload.get('dedupe_key') or ''}"[:160],
    }


def safe_text(payload: dict[str, Any]) -> dict[str, Any]:
    tidy = text.defang if payload.get("category") in DEFANGED else text.clean
    return {**payload, "title": tidy(payload.get("title") or "", 200), "message": tidy(payload.get("message") or "", 4000)}


def update_out(row: Update, labels: dict[int, str]) -> UpdateOut:
    return UpdateOut(
        id=row.id,
        created_at=row.created_at,
        level=row.level if row.level in LEVEL_RANK else "info",
        category=row.category,
        title=row.title,
        message=row.message,
        account_id=row.account_id,
        account_label=labels.get(row.account_id) if row.account_id else None,
        intent_id=row.intent_id,
        repeats=row.repeats or 0,
        last_seen_at=row.last_seen_at,
        read_at=row.read_at,
        telegram=TelegramDelivery(
            status=row.telegram_status, sent_at=row.telegram_sent_at, error=row.telegram_error
        ),
    )


def _split(value: str | None) -> list[str]:
    return [part.strip().lower() for part in (value or "").split(",") if part.strip()]


async def _unread(db: AsyncSession) -> tuple[int, str | None]:
    rows = await queries.unread_by_level(db)
    count = sum(n for _, n in rows)
    highest = max((level for level, _ in rows if level in LEVEL_RANK), key=LEVEL_RANK.get, default=None)
    return count, highest


async def list_updates(
    db: Db,
    level: str | None = None,
    category: str | None = None,
    unread: bool = False,
    account_id: int | None = None,
    before: int | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> UpdatePage:
    levels = [value for value in _split(level) if value in LEVEL_RANK]
    categories = _split(category)
    rows = list(await queries.updates_page(db, levels, categories, unread, account_id, before, limit))
    more = len(rows) > limit
    rows = rows[:limit]
    labels = {a.id: a.label for a in await queries.accounts(db)}
    return UpdatePage(
        items=[update_out(row, labels) for row in rows],
        next_before=rows[-1].id if more and rows else None,
    )


async def unread_count(db: Db) -> UnreadCount:
    count, highest = await _unread(db)
    return UnreadCount(count=count, highest_level=highest)


async def mark_read(body: MarkRead, db: Db) -> MarkedRead:
    if not body.all:
        if not body.ids:
            count, _ = await _unread(db)
            return MarkedRead(updated=0, unread=count)
    result = await queries.mark_read(db, body.all, body.ids, utcnow())
    await db.commit()
    count, _ = await _unread(db)
    return MarkedRead(updated=result.rowcount or 0, unread=count)
