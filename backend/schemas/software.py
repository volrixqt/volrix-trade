from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SoftwareAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["check", "download", "install", "settings"]
    version: str = Field(default="", max_length=48)
    mode: Literal["manual", "download", "automatic"] = "download"
    hour: int = Field(default=3, ge=0, le=23)
