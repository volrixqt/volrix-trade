from __future__ import annotations

from datetime import date, timedelta

from core.scheduling.market_calendar import SEGMENT_NAMES, SHOWN_SEGMENTS, Calendar

from ...database.calendar_store import load_calendar
from ..updates import post_update

NOTICE_DAYS = 7


def closed_specials(calendar: Calendar, day: date) -> tuple[list[str], list[str]]:
    names: list[str] = []
    markets: list[str] = []
    for segment in SHOWN_SEGMENTS:
        found = calendar.day(segment, day)
        if found.specials and not found.open and found.override is None:
            names.extend(title.rstrip("* ") for title in found.specials)
            markets.append(SEGMENT_NAMES[segment])
    return list(dict.fromkeys(names)), markets


async def post_special_days(db, today: date) -> None:
    calendar = await load_calendar(db, today, today + timedelta(days=NOTICE_DAYS))
    for offset in range(NOTICE_DAYS + 1):
        day = today + timedelta(days=offset)
        names, markets = closed_specials(calendar, day)
        if not markets:
            continue
        listed = ",".join(s for s in SHOWN_SEGMENTS if calendar.day(s, day).specials)
        await post_update(
            db,
            level="warning",
            category="calendar",
            title=f"Special session on {day:%a} {day.day} {day:%b %Y}: closed unless you open it",
            message=f"Volrix lists {', '.join(names)}. {', '.join(markets)} stay closed that day, so strategies "
            "don't run there. To trade, open the day with the exchange's hours in Calendar → Market. "
            "To leave it closed, do nothing.",
            dedupe_key=f"calendar:special:{day.isoformat()}:{listed}",
            cooldown=(NOTICE_DAYS + 1) * 24 * 3600,
        )
