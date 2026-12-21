from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BulkAction = Literal["login", "check_session", "logout", "disable", "enable"]


class BulkIn(BaseModel):
    action: BulkAction
    account_ids: list[int] = Field(min_length=1, max_length=200)
    force: bool = False


class BulkResult(BaseModel):
    account_id: int
    label: str | None
    outcome: Literal["done", "skipped", "failed"]
    message: str
    needs_force: bool = False


class BulkOut(BaseModel):
    action: BulkAction
    done: int
    skipped: int
    failed: int
    results: list[BulkResult]
