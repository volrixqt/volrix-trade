from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..services.ticker import chains

MAX_SYMBOLS = 24
MAX_STRADDLES = 12


class SymbolIn(BaseModel):
    key: str = Field(max_length=40)
    label: str = Field("", max_length=40)


class StraddleIn(BaseModel):
    segment: str = Field(max_length=20)
    underlying: str = Field(max_length=40)
    expiry: str = Field(chains.NEAREST, max_length=20)


class ItemIn(BaseModel):
    kind: Literal["symbol", "straddle"]
    key: str = Field("", max_length=40)
    label: str = Field("", max_length=40)
    segment: str = Field("", max_length=20)
    underlying: str = Field("", max_length=40)
    expiry: str = Field(chains.NEAREST, max_length=20)


class TickerIn(BaseModel):
    items: list[ItemIn] = Field(default_factory=list, max_length=MAX_SYMBOLS + MAX_STRADDLES)
    symbols: list[SymbolIn] = Field(default_factory=list, max_length=MAX_SYMBOLS)
    straddles: list[StraddleIn] = Field(default_factory=list, max_length=MAX_STRADDLES)
