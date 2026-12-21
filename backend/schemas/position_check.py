from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PositionCheckIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: Any = Field(None, description="true or false")
    every_seconds: Any = Field(None, description="whole seconds, 5 to 300")
    reads: Any = Field(None, description="differing reads in a row before the alert, 1 to 10")
    settle_seconds: Any = Field(None, description="whole seconds, 0 to 120")
    max_age_seconds: Any = Field(None, description="whole seconds, 0 to 60")
    unreadable_reads: Any = Field(None, description="failed reads in a row before the warning, 1 to 60")
