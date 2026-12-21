from __future__ import annotations

from typing import Any

from fastapi import Request

from brokers.shared.history import HISTORY
from core.marketdata.settings import KEY as MARKET_DATA_KEY
from core.marketdata.settings import MarketDataSettings, check
from core.marketdata.settings import load as load_market_data
from core.messaging.messaging import SETTINGS_UPDATED

from ...database import stream_live as queries
from ...database.session import Db, ReadSessionLocal, utcnow
from ...database.updates import load_setting, save_setting
from ...exceptions.errors import FieldErrors
from ...schemas.stream_live import MarketDataIn
from ..updates import post_update


async def market_data_settings() -> MarketDataSettings:
    async with ReadSessionLocal() as db:
        value = load_market_data(await load_setting(db, MARKET_DATA_KEY))
    return value


LABELS = {
    "keep_candles": "Keep minute candles after the day",
    "tick_days": "Days of raw ticks to keep",
    "open_interest": "Stream open interest",
    "greeks": "Calculate Greeks",
    "stale_seconds": "Fail over after a silent connection for (s)",
    "stable_seconds": "Fail back after the primary is healthy for (s)",
    "history": "Download historical data",
    "history_equity_days": "Days of spot and equity history",
    "history_option_days": "Days of option history",
    "history_accounts": "Download history from",
}


def _shown(value: Any, labels: dict[int, str]) -> str:
    if not isinstance(value, list | tuple):
        return str(value)
    if not value:
        return "automatic order"
    return ", ".join(labels.get(a, f"#{a}") for a in value)


async def read_market_data(db: Db) -> dict[str, Any]:
    value = load_market_data(await load_setting(db, MARKET_DATA_KEY))
    await db.commit()
    return value.to_dict()


async def save_market_data(body: MarketDataIn, request: Request, db: Db) -> dict[str, Any]:
    current = load_market_data(await load_setting(db, MARKET_DATA_KEY))
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    updated, errors = check(changes, current)
    if errors:
        raise FieldErrors(errors)
    if changes.get("history_accounts"):
        accounts = {a.id: a for a in await queries.accounts(db)}
        unsupported = [
            accounts[i].label
            for i in updated.history_accounts
            if i in accounts and accounts[i].broker not in HISTORY
        ]
        if unsupported:
            raise FieldErrors(
                {"history_accounts": f"{', '.join(unsupported)} can't download history. Leave it out."}
            )
    before, after = current.to_dict(), updated.to_dict()
    keys = [k for k in after if before.get(k) != after[k]]
    labels: dict[int, str] = {}
    if any(isinstance(after[k], list) for k in keys):
        labels = {a.id: a.label for a in await queries.accounts(db)}
    changed = [
        f"{LABELS.get(k, k)}: {_shown(before.get(k), labels)} → {_shown(after[k], labels)}" for k in keys
    ]
    if changed:
        await save_setting(db, MARKET_DATA_KEY, after)
        await post_update(
            db,
            level="info",
            category="streams",
            title="Market-data settings changed",
            message="\n".join(changed),
        )
    await db.commit()
    if changed:
        await request.app.state.messaging.publish(
            SETTINGS_UPDATED, {"key": MARKET_DATA_KEY, "at": utcnow().isoformat()}
        )
    return after
