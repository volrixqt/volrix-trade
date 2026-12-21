from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, field_validator

from .updates import LEVELS, Level

TOKEN = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,64}")
CHAT_ID = re.compile(r"-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31}")
USER_ID = re.compile(r"\d{1,20}")
CONTROL_MODES = ("off", "read", "act")
MAX_USERS = 20

Control = Literal["off", "read", "act"]


class TelegramOut(BaseModel):
    bot_token_set: bool
    bot_token_error: str | None
    chat_id: str
    levels: list[Level]
    enabled: bool
    control: Control
    control_users: list[str]
    control_state: str
    control_error: str | None


def _clean_token(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if not TOKEN.fullmatch(value):
        raise ValueError(
            "This doesn't look like a bot token. It looks like 123456789:AAF… (from @BotFather)."
        )
    return value


class TelegramIn(BaseModel):
    bot_token: str | None = None
    chat_id: str | None = None
    levels: list[str] | None = None
    enabled: bool | None = None
    control: Control | None = None
    control_users: list[str] | None = None

    clean_token = field_validator("bot_token")(_clean_token)

    @field_validator("control_users", mode="before")
    @classmethod
    def check_users(cls, value: object) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = [part for part in re.split(r"[\s,]+", value) if part]
        if not isinstance(value, list):
            raise ValueError("Give Telegram user IDs as a list of numbers.")
        users: list[str] = []
        for item in value:
            text = str(item).strip()
            if not USER_ID.fullmatch(text):
                raise ValueError(f"{text[:30]} isn't a Telegram user ID: use the number, like 123456789.")
            if text not in users:
                users.append(text)
        if len(users) > MAX_USERS:
            raise ValueError(f"Allow at most {MAX_USERS} people.")
        return users

    @field_validator("chat_id")
    @classmethod
    def check_chat(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if value and not CHAT_ID.fullmatch(value):
            raise ValueError("Use a numeric chat ID like 123456789 (or -100… for a group), or @channelname.")
        return value

    @field_validator("levels")
    @classmethod
    def check_levels(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        unknown = [level for level in value if level not in LEVELS]
        if unknown:
            raise ValueError(f"Choose from: {', '.join(LEVELS)}.")
        return [level for level in LEVELS if level in value]


class TelegramProbe(BaseModel):
    bot_token: str | None = None
    chat_id: str | None = None

    clean_token = field_validator("bot_token")(_clean_token)


class TelegramChat(BaseModel):
    id: str
    type: str
    name: str


class TelegramChats(BaseModel):
    chats: list[TelegramChat]


class TelegramTestResult(BaseModel):
    ok: bool
    chat_id: str
