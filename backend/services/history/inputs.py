from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from brokers.shared.history import HISTORY
from core.marketdata.plan_inputs import PlanInputs, Source
from core.marketdata.settings import KEY as MARKET_DATA_KEY
from core.marketdata.settings import MarketDataSettings
from core.marketdata.settings import load as load_market_data
from core.scheduling.market_calendar import SNAPSHOT_DAYS, ist_today

from ...database import history as queries
from ...database.calendar_store import HISTORY_DAYS, load_calendar
from ...database.session import ReadSessionLocal, utcnow
from ...database.streams import stored_selections
from ...database.updates import load_setting
from ..accounts.accounts_sessions import session_active
from ..streams.needs import strategy_selections
from ..streams.preview import load_universes
from ..streams.streams import to_selection

BROKER_ORDER = ("kite", "fyers", "angelone", "fivepaisa", "arrow", "upstox", "nubra", "pocketful", "kotak")


def source_order(accounts: Sequence[Source], chosen: Sequence[int]) -> list[Source]:
    by_id = {a.id: a for a in accounts}
    if chosen:
        return [by_id[i] for i in chosen if i in by_id]
    rank = {broker: n for n, broker in enumerate(BROKER_ORDER)}
    return sorted(accounts, key=lambda a: (rank.get(a.broker, len(rank)), a.id))


async def sources(db) -> tuple[list[Source], MarketDataSettings]:
    accounts = (await queries.accounts_by_id(db)).all()
    settings = load_market_data(await load_setting(db, MARKET_DATA_KEY))
    found = [Source(a.id, a.broker, a.label, session_active(a)) for a in accounts if a.broker in HISTORY]
    return source_order(found, settings.history_accounts), settings


async def plan_inputs() -> dict[str, Any]:
    today = ist_today(utcnow())
    start, end = today - timedelta(days=HISTORY_DAYS), today + timedelta(days=SNAPSHOT_DAYS)
    async with ReadSessionLocal() as db:
        selections = [to_selection(row, accounts) for row, accounts in await stored_selections(db)]
        selections += await strategy_selections(db, selections)
        universes = await load_universes(db)
        order, settings = await sources(db)
        calendar = await load_calendar(db, start, end)
    inputs = PlanInputs(selections, universes, order, settings, calendar.snapshot(start, end))
    return {"ok": True, **inputs.to_dict()}
