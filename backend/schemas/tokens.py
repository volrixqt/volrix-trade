from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Scope = Literal["read", "full"]
MAX_EXPIRY_DAYS = 3650


class TokenOut(BaseModel):
    id: int
    name: str
    prefix: str
    scope: Scope
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    expired: bool = False


class NewTokenOut(TokenOut):
    token: str


class TokenConfirm(BaseModel):
    password: str = Field(max_length=1024)
    code: str | None = Field(None, max_length=64)


class TokenIn(TokenConfirm):
    name: str
    scope: Scope = "read"
    expires_in_days: int | None = Field(None, ge=1, le=MAX_EXPIRY_DAYS)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Name the token, for example the script or MCP client that uses it.")
        if len(value) > 80:
            raise ValueError("Keep the name under 80 characters.")
        return value
