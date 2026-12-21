from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator

LEVELS = ("info", "warning", "error", "critical")
DEFAULT_TELEGRAM_LEVELS = ("warning", "error", "critical")

Level = Literal["info", "warning", "error", "critical"]


class TelegramDelivery(BaseModel):
    status: str | None
    sent_at: datetime | None
    error: str | None


class UpdateOut(BaseModel):
    id: int
    created_at: datetime
    level: Level
    category: str
    title: str
    message: str
    account_id: int | None
    account_label: str | None
    intent_id: str | None
    repeats: int
    last_seen_at: datetime | None
    read_at: datetime | None
    telegram: TelegramDelivery


class UpdatePage(BaseModel):
    items: list[UpdateOut]
    next_before: int | None


class UnreadCount(BaseModel):
    count: int
    highest_level: Level | None


class MarkRead(BaseModel):
    ids: list[int] = []
    all: bool = False

    @field_validator("ids")
    @classmethod
    def limit_ids(cls, value: list[int]) -> list[int]:
        if len(value) > 1000:
            raise ValueError("Mark at most 1000 updates at a time.")
        return value


class MarkedRead(BaseModel):
    updated: int
    unread: int
