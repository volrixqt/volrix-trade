from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from brokers.shared.capabilities import CAPABILITIES
from core.scheduling.autologin import IST, InvalidLoginTime, LoginSchedule, parse_login_time
from core.scheduling.market_calendar import Calendar

from ...database.calendar_store import current_calendar
from ...models import BrokerAccount
from .accounts_sessions import logged_in_today


def broker_segments(broker: str) -> tuple[str, ...]:
    caps = CAPABILITIES.get(broker)
    return caps.segments if caps else ("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO")


def login_schedule(account: BrokerAccount, now: datetime | None = None) -> LoginSchedule:
    try:
        at = parse_login_time(account.auto_login_time)
    except InvalidLoginTime:
        at = parse_login_time(None)
    return LoginSchedule(
        account_id=account.id,
        at=at,
        label=account.label,
        broker=account.broker,
        logged_in_today=logged_in_today(account, now),
        last_run=account.auto_login_last_date,
        segments=broker_segments(account.broker),
    )


async def login_calendar(db: AsyncSession, now: datetime | None = None) -> Calendar:
    calendar = await current_calendar(db, now)
    await db.commit()
    return calendar


def ist_clock(value: datetime | None) -> str:
    return value.astimezone(IST).strftime("%d %b %H:%M IST") if value else "unknown"
