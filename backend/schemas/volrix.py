from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

MAX_FILE_BYTES = 4 * 1024 * 1024


class ConnectIn(BaseModel):
    origin: str = Field(max_length=300)
    return_to: str = Field("/", max_length=300)


class CallbackIn(BaseModel):
    state: str = Field(max_length=100)
    code: str | None = Field(None, max_length=2000)
    error: str | None = Field(None, max_length=200)


class ChatOut(BaseModel):
    mode: Literal["off", "read", "act"]
    status: str
    detail: str | None
    setup_url: str | None


class AccountOut(BaseModel):
    id: int
    sub: str
    email: str
    name: str
    connected_at: datetime
    last_used_at: datetime | None
    needs_reconnect: bool
    last_error: str | None
    chat: ChatOut


class CallbackOut(BaseModel):
    account: AccountOut
    return_to: str


class ImportedOut(BaseModel):
    strategy_id: int
    name: str
    revision: int


class ChatIn(BaseModel):
    mode: Literal["off", "read", "act"]


class ChatActionOut(BaseModel):
    id: int
    at: datetime
    account_id: int | None
    email: str
    mode: str
    method: str
    tool: str
    summary: str
    outcome: str
    detail: str
    duration_ms: int


class ChatActionsOut(BaseModel):
    items: list[ChatActionOut]
    total: int
    limit: int
    offset: int
    other_calls: dict[str, int]


class FileIn(BaseModel):
    text: str = Field(max_length=MAX_FILE_BYTES)


class LinkIn(BaseModel):
    url: str = Field(max_length=500)


class DraftOut(BaseModel):
    title: str
    name: str
    description: str
    code: str | None
    market: str | None
    market_name: str | None
    symbol: str | None
    timeframe: int | None
    intraday: bool | None
    params: dict[str, Any] | None
    notes: list[str]
    problem: str | None
    source: dict[str, Any]


class DraftsOut(BaseModel):
    drafts: list[DraftOut]
    folder: str | None = None
