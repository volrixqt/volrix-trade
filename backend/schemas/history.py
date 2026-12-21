from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class ControlIn(BaseModel):
    action: Literal["run", "stop"]
