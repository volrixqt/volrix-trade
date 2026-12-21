from __future__ import annotations

from functools import cache
from pathlib import Path

from fastapi import HTTPException, status

from ..schemas.guide import GuideOut, GuideTopicOut

FOLDER = Path(__file__).resolve().parent.parent / "guide"
TOPICS = (
    "overview",
    "strategy_code",
    "examples",
    "create_and_run",
    "accounts_and_markets",
    "instruments",
    "monitoring",
    "safety",
)


@cache
def _text(topic: str) -> str:
    return (FOLDER / f"{topic}.md").read_text(encoding="utf-8")


def _title(topic: str) -> str:
    return _text(topic).splitlines()[0].lstrip("# ").strip()


def briefing() -> str:
    return _text("briefing")


def topics() -> list[GuideTopicOut]:
    return [GuideTopicOut(topic=topic, title=_title(topic)) for topic in TOPICS]


async def read_guide(topic: str = "overview") -> GuideOut:
    if topic not in TOPICS:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"There is no guide topic {topic}. Topics: {', '.join(TOPICS)}."
        )
    return GuideOut(topic=topic, title=_title(topic), text=_text(topic), topics=topics())
