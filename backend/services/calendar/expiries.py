from __future__ import annotations

import logging
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from core.messaging.messaging import CALENDAR_EXPIRIES, decode, encode
from core.scheduling.market_calendar import IST, ist_today

from ...database import calendar_events as queries
from ...database.calendar_store import EXPIRY, SYNC_KEY
from ...database.session import ReadSessionLocal
from ...database.updates import load_setting
from ...models import CalendarEvent

log = logging.getLogger("volrix.calendar")

MARKETS = ("NSE", "BSE", "MCX", "DELTA")
EXPIRY_MARKETS = ",".join(MARKETS)
CONTRACT_TYPES = ("OPTIONS", "FUTURES", "MOVE_OPTIONS")
DROPPED = ("cancelled", "canceled", "withdrawn")
HISTORY_DAYS = 120
AHEAD_DAYS = 120
MAX_SPAN_DAYS = 3 * 366
DELETE_CHUNK = 400
INDEX_MAX_AGE = 600.0


def expiry_window(today: date) -> tuple[date, date]:
    return today - timedelta(days=HISTORY_DAYS), today + timedelta(days=AHEAD_DAYS)


def _day(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _moment(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _names(values: Any, limit: int = 3000) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return sorted({str(v).strip().upper() for v in values if str(v).strip()})[:limit]


def expiry_row(raw: dict[str, Any], now: datetime) -> CalendarEvent | None:
    if str(raw.get("event_type") or "") != EXPIRY:
        return None
    status = str(raw.get("status") or "confirmed").strip().lower()
    if status in DROPPED:
        return None
    ident = str(raw.get("id") or "").strip()
    day = _day(raw.get("start_date"))
    markets = [m for m in _names(raw.get("markets")) if m in MARKETS]
    if not ident or len(ident) > 80 or day is None or not markets:
        return None
    at = _moment(raw.get("starts_at"))
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    kinds = meta.get("contract_types")
    details = {
        "expiry_type": str(raw.get("expiry_type") or "unknown")[:20],
        "contract_types": _names(raw.get("contract_types"), 10),
        "symbols": _names(raw.get("symbols")),
        "group": str(raw.get("group") or "")[:100] or None,
        "kinds": sorted({str(k) for k in kinds if isinstance(k, str)}) if isinstance(kinds, list) else [],
        "date_precision": str(meta.get("date_precision") or "")[:20] or None,
    }
    return CalendarEvent(
        id=ident,
        event_type=EXPIRY,
        title=str(raw.get("title") or "Expiry")[:200],
        start_date=day,
        end_date=day,
        markets=markets,
        segments=_names(raw.get("segments"), 30),
        status=status[:20],
        starts_at=at.astimezone(UTC).isoformat() if at else None,
        timezone=str(raw.get("timezone") or "")[:40] or None,
        details=details,
        fetched_at=now,
    )


async def store_expiries(db, raw_events: list[dict[str, Any]], end: date, today: date, now: datetime) -> int:
    rows: dict[str, CalendarEvent] = {}
    for raw in raw_events:
        row = expiry_row(raw, now)
        if row is not None:
            rows[row.id] = row
    ids = list(rows)
    if ids:
        await queries.delete_expiries_not_in(db, today, end, ids)
    for first in range(0, len(ids), DELETE_CHUNK):
        await queries.delete_events(db, ids[first : first + DELETE_CHUNK])
    queries.add_events(db, rows.values())
    index.invalidate()
    return len(rows)


def is_vanilla(details: dict[str, Any], title: str) -> bool:
    types = details.get("contract_types") or []
    if "OPTIONS" not in types:
        return False
    if "MOVE_OPTIONS" not in types:
        return True
    kinds = details.get("kinds") or []
    if kinds:
        return any(kind in ("call_options", "put_options") for kind in kinds)
    return "move" not in (title or "").lower()


def has_type(details: dict[str, Any], title: str, contract_type: str | None) -> bool:
    if contract_type is None:
        return True
    if contract_type == "OPTIONS":
        return is_vanilla(details, title)
    return contract_type in (details.get("contract_types") or ())


def _ist(value: str | None) -> str | None:
    moment = _moment(value)
    return moment.astimezone(IST).isoformat() if moment else None


@dataclass(frozen=True)
class Entry:
    day: date
    at: str | None
    expiry_type: str
    contract_types: tuple[str, ...]
    status: str
    details: dict[str, Any]
    title: str

    def out(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "at": self.at,
            "expiry_type": self.expiry_type,
            "contract_types": list(self.contract_types),
            "status": self.status,
        }


def _entry(row: CalendarEvent) -> Entry:
    details = row.details or {}
    return Entry(
        day=row.start_date,
        at=_ist(row.starts_at),
        expiry_type=details.get("expiry_type") or "unknown",
        contract_types=tuple(details.get("contract_types") or ()),
        status=row.status or "confirmed",
        details=details,
        title=row.title,
    )


def _sort_key(entry: Entry) -> tuple[date, str, str]:
    return entry.day, entry.at or "", entry.expiry_type


@dataclass
class ExpiryIndex:
    by_key: dict[tuple[str, str], list[Entry]] = field(default_factory=dict)
    days: dict[tuple[str, str], list[date]] = field(default_factory=dict)
    token: tuple[Any, ...] | None = None
    built_at: float = 0.0
    generation: int = 0
    builds: int = 0

    def invalidate(self) -> None:
        self.generation += 1
        self.token = None

    def fresh(self, token: tuple[Any, ...]) -> bool:
        return self.token == token and time.monotonic() - self.built_at < INDEX_MAX_AGE

    def build(self, rows, token: tuple[Any, ...]) -> None:
        by_key: dict[tuple[str, str], list[Entry]] = {}
        for row in rows:
            entry = _entry(row)
            for market in row.markets or ():
                for symbol in entry.details.get("symbols") or ():
                    by_key.setdefault((market, symbol), []).append(entry)
        for entries in by_key.values():
            entries.sort(key=_sort_key)
        self.by_key = by_key
        self.days = {key: [entry.day for entry in entries] for key, entries in by_key.items()}
        self.token = token
        self.built_at = time.monotonic()
        self.builds += 1

    def find(
        self, market: str, symbol: str, start: date, end: date, contract_type: str | None = None
    ) -> list[dict[str, Any]]:
        key = (market, symbol)
        entries = self.by_key.get(key)
        if not entries:
            return []
        days = self.days[key]
        first, last = bisect_left(days, start), bisect_right(days, end)
        return [
            entry.out()
            for entry in entries[first:last]
            if has_type(entry.details, entry.title, contract_type)
        ]


index = ExpiryIndex()


async def _ready(db, synced_at: Any) -> ExpiryIndex:
    token = (index.generation, synced_at, db.bind)
    if not index.fresh(token):
        index.build(await queries.expiries_between(db, date.min, date.max), token)
    return index


async def find_expiries(
    db,
    market: str,
    symbol: str,
    start: date,
    end: date,
    contract_type: str | None = None,
    synced_at: Any = None,
) -> list[dict[str, Any]]:
    ready = await _ready(db, synced_at)
    return ready.find(market, symbol, start, end, contract_type)


class BadRequest(ValueError):
    pass


def parse_request(payload: dict[str, Any], today: date) -> tuple[str, str, date, date, str | None]:
    market = str(payload.get("market") or "").strip().upper()
    if market not in MARKETS:
        raise BadRequest("Give the market: NSE, BSE, MCX or DELTA.")
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not symbol or len(symbol) > 100:
        raise BadRequest("Give the symbol, for example NIFTY or BTC.")
    start, end = payload.get("start"), payload.get("end")
    first = _day(start) if start else today - timedelta(days=HISTORY_DAYS)
    last = _day(end) if end else today + timedelta(days=AHEAD_DAYS)
    if first is None or last is None:
        raise BadRequest("Give start and end as YYYY-MM-DD dates.")
    if first > last:
        raise BadRequest("The start date is after the end date.")
    if (last - first).days > MAX_SPAN_DAYS:
        raise BadRequest(f"Ask for at most {MAX_SPAN_DAYS} days at once.")
    kind = payload.get("contract_type")
    kind = str(kind).strip().upper() if kind else None
    if kind is not None and kind not in CONTRACT_TYPES:
        raise BadRequest("The contract type must be OPTIONS, FUTURES, MOVE_OPTIONS or empty.")
    return market, symbol, first, last, kind


async def expiries_reply(db, payload: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    try:
        market, symbol, start, end, kind = parse_request(payload, today or ist_today())
    except BadRequest as exc:
        return {"ok": False, "error": str(exc)}
    status = await load_setting(db, SYNC_KEY)
    synced_at = status.get("expiries_synced_at")
    expiries = await find_expiries(db, market, symbol, start, end, kind, synced_at)
    return {"ok": True, "expiries": expiries, "synced_at": synced_at}


async def serve(nc) -> None:
    async def on_request(message) -> None:
        try:
            async with ReadSessionLocal() as db:
                reply = await expiries_reply(db, decode(message.data))
        except Exception as exc:
            log.exception("Couldn't read the calendar expiries")
            reply = {"ok": False, "error": f"The expiry read failed ({type(exc).__name__})."}
        await message.respond(encode(reply))

    await nc.subscribe(CALENDAR_EXPIRIES, cb=on_request)
