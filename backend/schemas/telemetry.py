from __future__ import annotations

from pydantic import BaseModel, Field


class TelemetryIn(BaseModel):
    enabled: bool = Field(
        strict=True,
        description="true sends anonymous usage statistics every hour; false stops and clears them"
    )
