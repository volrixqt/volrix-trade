from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class DomainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(max_length=300, description="a domain or subdomain you own, e.g. trade.example.com")
