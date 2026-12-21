from __future__ import annotations

from pydantic import BaseModel


class GuideTopicOut(BaseModel):
    topic: str
    title: str


class GuideOut(BaseModel):
    topic: str
    title: str
    text: str
    topics: list[GuideTopicOut]
