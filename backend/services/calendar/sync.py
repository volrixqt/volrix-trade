from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from core.messaging.messaging import CALENDAR_UPDATED, decode
from core.scheduling.market_calendar import HOLIDAY, SPECIAL_SESSION, Event, ist_today

from ...database import calendar_events as queries
from ...database.calendar_store import EXPIRY, SYNC_KEY, parse_moment
from ...database.session import SessionLocal, utcnow
from ...database.updates import load_setting, save_setting
from ...models import CalendarEvent
from ..updates import post_update
from .expiries import EXPIRY_MARKETS, expiry_window, store_expiries
from .expiries import index as expiry_index
from .special_days import post_special_days

log = logging.getLogger("volrix.calendar")

PAGE_SIZE = 500
MAX_PAGES = 40
HISTORY_DAYS = 7
AHEAD_MONTHS = 12
STALE_AFTER = timedelta(hours=24)
TIMEOUT = httpx.Timeout(20, connect=10)
RETRY_DELAY = 15 * 60
MAX_DELIVERIES = 3
MARKETS = "NSE,BSE,MCX"
TYPES = "holiday,special_session"
INFO_TYPES = ("macro", "budget", "policy_change", "maintenance")
INFO_MARKETS = "NSE,BSE,MCX,INDIA,US"
PAGE_PAUSE = 0.5
RATE_LIMIT_RETRIES = 5
RATE_LIMIT_PAUSE = 2.0
MAX_RATE_LIMIT_PAUSE = 60.0
MIN_KEPT = 0.5

Publish = Callable[[str, dict], Awaitable[None]]


class SyncFailed(Exception):
    pass


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    for last in (31, 30, 29, 28):
        try:
            return date(year, month, min(day.day, last))
        except ValueError:
            continue
    raise ValueError(day)


def sync_window(today: date) -> tuple[date, date]:
    return today - timedelta(days=HISTORY_DAYS), add_months(today, AHEAD_MONTHS)


def is_fresh(status: dict[str, Any], now: datetime) -> bool:
    last = parse_moment(status.get("last_success_at"))
    return last is not None and now - last < STALE_AFTER


def retry_pause(response: httpx.Response, attempt: int, base: float) -> float:
    try:
        wait = float(response.headers.get("Retry-After") or "")
    except ValueError:
        wait = base * 2**attempt
    return max(0.0, min(wait, MAX_RATE_LIMIT_PAUSE))


class VolrixCalendar:
    def __init__(
        self,
        url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        page_size: int = PAGE_SIZE,
        page_pause: float = PAGE_PAUSE,
        rate_limit_pause: float = RATE_LIMIT_PAUSE,
    ):
        self.url = url
        self.transport = transport
        self.page_size = page_size
        self.page_pause = page_pause
        self.rate_limit_pause = rate_limit_pause

    async def _get(self, client: httpx.AsyncClient, params: dict[str, Any]) -> httpx.Response:
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                response = await client.get(self.url, params=params)
            except httpx.HTTPError as exc:
                raise SyncFailed(f"couldn't reach the Volrix calendar ({type(exc).__name__})") from None
            if response.status_code != 429:
                return response
            if attempt < RATE_LIMIT_RETRIES:
                await asyncio.sleep(retry_pause(response, attempt, self.rate_limit_pause))
        raise SyncFailed("the Volrix calendar kept answering HTTP 429 (too many requests)")

    async def fetch_info(self, start: date, end: date) -> list[dict[str, Any]]:
        return await self.fetch(start, end, types=",".join(INFO_TYPES), markets=INFO_MARKETS)

    async def fetch_expiries(self, start: date, end: date) -> list[dict[str, Any]]:
        return await self.fetch(start, end, types=EXPIRY, markets=EXPIRY_MARKETS, extra={"fno_only": "false"})

    async def fetch(
        self,
        start: date,
        end: date,
        *,
        types: str = TYPES,
        markets: str = MARKETS,
        extra: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        params = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "markets": markets,
            "types": types,
            "order": "asc",
            "limit": self.page_size,
            **(extra or {}),
        }
        events: list[dict[str, Any]] = []
        offset, total = 0, 0
        async with httpx.AsyncClient(
            transport=self.transport, timeout=TIMEOUT, headers={"User-Agent": "VolrixLive/1"}
        ) as client:
            for page_number in range(MAX_PAGES):
                if page_number and self.page_pause:
                    await asyncio.sleep(self.page_pause)
                response = await self._get(client, {**params, "offset": offset})
                if response.status_code != 200:
                    raise SyncFailed(f"the Volrix calendar answered HTTP {response.status_code}")
                try:
                    body = response.json()
                except ValueError:
                    raise SyncFailed("the Volrix calendar didn't return JSON") from None
                data = body.get("data") if isinstance(body, dict) else None
                if not isinstance(data, dict) or not isinstance(data.get("events"), list):
                    raise SyncFailed("the Volrix calendar returned an unexpected response")
                if body.get("status") is False:
                    raise SyncFailed(str(body.get("message") or "the Volrix calendar reported an error"))
                page = [item for item in data["events"] if isinstance(item, dict)]
                events.extend(page)
                try:
                    total = int(data.get("total") or 0)
                    following = None if data.get("next_offset") is None else int(data["next_offset"])
                except (TypeError, ValueError):
                    raise SyncFailed("the Volrix calendar returned an unexpected page") from None
                if following is None or not page or following >= total:
                    break
                if following <= offset:
                    raise SyncFailed("the Volrix calendar's paging didn't advance")
                offset = following
            else:
                raise SyncFailed(f"the Volrix calendar needed more than {MAX_PAGES} pages")
        if len(events) < total:
            raise SyncFailed(f"the Volrix calendar returned {len(events)} of {total} events")
        return events


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def info_row(raw: dict[str, Any], now: datetime) -> CalendarEvent | None:
    kind = str(raw.get("event_type") or "")
    status = str(raw.get("status") or "").lower()
    start = _day(raw.get("start_date"))
    if (
        kind not in INFO_TYPES
        or not raw.get("id")
        or start is None
        or status in ("cancelled", "canceled", "withdrawn")
    ):
        return None
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    details = {**meta, "symbols": [str(s) for s in raw.get("symbols") or ()]}
    if raw.get("importance"):
        details["importance"] = str(raw["importance"])
    return CalendarEvent(
        id=str(raw["id"])[:80],
        event_type=kind,
        title=str(raw.get("title") or kind)[:200],
        start_date=start,
        end_date=max(_day(raw.get("end_date")) or start, start),
        markets=[str(m) for m in raw.get("markets") or ()],
        segments=[str(s) for s in raw.get("segments") or ()],
        status=status[:20] or None,
        starts_at=str(raw.get("starts_at"))[:40] if raw.get("starts_at") else None,
        timezone=str(raw.get("timezone") or "")[:40] or None,
        details=details,
        fetched_at=now,
    )


def _count(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def plausible(mapped: int, existing: Any, what: str, required: bool = True) -> None:
    before = _count(existing)
    if mapped == 0 and (required or before > 0):
        raise SyncFailed(f"the Volrix calendar returned no {what}")
    if before > 0 and mapped < MIN_KEPT * before:
        raise SyncFailed(
            f"the Volrix calendar returned only {mapped} {what}, fewer than half of the {before} "
            "from the last good sync"
        )


async def store_info(
    db, raw_events: list[dict[str, Any]], start: date, end: date, now: datetime, existing: Any = 0
) -> int:
    rows = {row.id: row for row in (info_row(raw, now) for raw in raw_events) if row is not None}
    plausible(len(rows), existing, "economy and exchange events")
    await queries.delete_events_between(db, INFO_TYPES, start, end)
    await queries.delete_events(db, list(rows))
    queries.add_events(db, rows.values())
    return len(rows)


def _row(raw: dict[str, Any], now: datetime) -> CalendarEvent | None:
    event = Event.from_volrix(raw)
    if event is None or not event.id:
        return None
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    return CalendarEvent(
        id=event.id[:80],
        event_type=event.kind,
        title=str(raw.get("title") or event.title)[:200],
        start_date=event.start,
        end_date=event.end,
        markets=[str(m) for m in raw.get("markets") or ()],
        segments=[str(s) for s in raw.get("segments") or ()],
        status=str(raw.get("status") or "")[:20] or None,
        starts_at=str(raw.get("starts_at"))[:40] if raw.get("starts_at") else None,
        timezone=str(raw.get("timezone") or "")[:40] or None,
        details=dict(meta),
        fetched_at=now,
    )


async def store(db, raw_events: list[dict[str, Any]], start: date, end: date, now: datetime) -> int:
    rows: dict[str, CalendarEvent] = {}
    for raw in raw_events:
        row = _row(raw, now)
        if row is not None:
            rows[row.id] = row
    existing = await queries.count_events_between(db, (HOLIDAY, SPECIAL_SESSION), start, end)
    plausible(len(rows), existing, "holidays", required=False)
    await queries.delete_events_between(db, (HOLIDAY, SPECIAL_SESSION), start, end)
    await queries.delete_events(db, list(rows))
    queries.add_events(db, rows.values())
    return len(rows)


class CalendarSync:
    def __init__(self, source: VolrixCalendar, publish: Publish | None = None):
        self.source = source
        self.publish = publish
        self.lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self.lock.locked()

    async def run(
        self, *, reason: str = "manual", only_if_stale: bool = False, now: datetime | None = None
    ) -> dict[str, Any] | None:
        async with self.lock:
            now = now or utcnow()
            async with SessionLocal() as db:
                status = await load_setting(db, SYNC_KEY)
                await db.commit()
            expiries_fresh = is_fresh({"last_success_at": status.get("expiries_synced_at")}, now)
            if only_if_stale and is_fresh(status, now) and expiries_fresh:
                log.info("Market calendar is up to date (%s)", reason)
                return None
            today = ist_today(now)
            start, end = sync_window(today)
            status = {**status, "last_attempt_at": now.isoformat()}
            try:
                raw = await self.source.fetch(start, end)
            except SyncFailed as exc:
                return await self._failed(status, exc, reason, now)
            expiry_start, expiry_end = expiry_window(today)
            expiry_raw: list[dict[str, Any]] | None = None
            expiry_error = None
            if self.source.page_pause:
                await asyncio.sleep(self.source.page_pause)
            try:
                expiry_raw = await self.source.fetch_expiries(expiry_start, expiry_end)
            except SyncFailed as exc:
                expiry_error = str(exc)
            info_raw: list[dict[str, Any]] | None = None
            fetch_info = getattr(self.source, "fetch_info", None)
            if fetch_info is not None:
                if self.source.page_pause:
                    await asyncio.sleep(self.source.page_pause)
                try:
                    info_raw = await fetch_info(start, end)
                except SyncFailed as exc:
                    log.warning("Market calendar events (economy, exchange changes) didn't sync: %s", exc)
            try:
                return await self._store(status, raw, info_raw, expiry_raw, expiry_error, reason, now)
            except SyncFailed as exc:
                return await self._failed(status, exc, reason, now)

    async def _failed(self, status: dict[str, Any], exc: SyncFailed, reason: str, now: datetime) -> dict[str, Any]:
        status.update(last_error=str(exc), last_error_at=now.isoformat())
        async with SessionLocal() as db:
            await save_setting(db, SYNC_KEY, status)
            await _post_failed(db, status, exc)
            await post_special_days(db, ist_today(now))
            await db.commit()
        log.warning("Market calendar sync failed (%s): %s", reason, exc)
        return status

    async def _store(
        self,
        status: dict[str, Any],
        raw: list[dict[str, Any]],
        info_raw: list[dict[str, Any]] | None,
        expiry_raw: list[dict[str, Any]] | None,
        expiry_error: str | None,
        reason: str,
        now: datetime,
    ) -> dict[str, Any]:
        today = ist_today(now)
        start, end = sync_window(today)
        expiry_start, expiry_end = expiry_window(today)
        holiday_error: SyncFailed | None = None
        mapped = 0
        async with SessionLocal() as db:
            try:
                mapped = await store(db, raw, start, end, now)
            except SyncFailed as exc:
                holiday_error = exc
            if info_raw is not None:
                try:
                    status.update(
                        info_events=await store_info(db, info_raw, start, end, now, status.get("info_events"))
                    )
                except SyncFailed as exc:
                    log.warning("Kept the stored economy and exchange events: %s", exc)
            if expiry_raw is not None:
                kept = await store_expiries(db, expiry_raw, expiry_end, today, now)
                status.update(
                    expiries_synced_at=now.isoformat(),
                    expiries_error=None,
                    expiries_error_at=None,
                    expiries_window_start=expiry_start.isoformat(),
                    expiries_window_end=expiry_end.isoformat(),
                    expiries=kept,
                )
            else:
                status.update(expiries_error=expiry_error, expiries_error_at=now.isoformat())
                await post_update(
                    db,
                    level="warning",
                    category="calendar",
                    title="Expiries from the market calendar didn't sync",
                    message=f"The expiry sync failed: {expiry_error}. Strategies keep the expiries "
                    "synced earlier and use their own estimate where none is stored.",
                    dedupe_key="calendar:expiries:failed",
                    cooldown=6 * 3600,
                )
            if holiday_error is None:
                status.update(
                    last_success_at=now.isoformat(),
                    last_error=None,
                    last_error_at=None,
                    window_start=start.isoformat(),
                    window_end=end.isoformat(),
                    events=len(raw),
                    mapped=mapped,
                )
            else:
                status.update(last_error=str(holiday_error), last_error_at=now.isoformat())
                await _post_failed(db, status, holiday_error)
            await post_special_days(db, today)
            await save_setting(db, SYNC_KEY, status)
            await db.commit()
        expiry_index.invalidate()
        if holiday_error is None:
            log.info("Market calendar synced: %d events, %d for our segments (%s)", len(raw), mapped, reason)
        else:
            log.warning("Market calendar holidays didn't sync (%s): %s", reason, holiday_error)
        if expiry_error:
            log.warning("Market calendar expiries didn't sync (%s): %s", reason, expiry_error)
        else:
            log.info("Market calendar expiries synced: %d (%s)", status.get("expiries", 0), reason)
        if self.publish is not None:
            await self.publish(CALENDAR_UPDATED, {"reason": "sync", "at": now.isoformat()})
        return status


async def _post_failed(db, status: dict[str, Any], exc: SyncFailed) -> None:
    last = parse_moment(status.get("last_success_at"))
    kept = (
        f"Keeping the calendar from the last good sync ({last.date().isoformat()}, "
        f"{status.get('mapped', 0)} events)."
        if last
        else "No calendar has been synced yet, so only the default market hours and your overrides apply."
    )
    await post_update(
        db,
        level="warning",
        category="calendar",
        title="Market calendar sync failed",
        message=f"The sync failed: {exc}. {kept}",
        dedupe_key="calendar:sync:failed",
        cooldown=6 * 3600,
    )


async def handle_job(sync: CalendarSync, message) -> None:
    payload = decode(message.data)
    status = await sync.run(
        reason=str(payload.get("reason") or "job"), only_if_stale=bool(payload.get("only_if_stale"))
    )
    failed = status is not None and (status.get("last_error") or status.get("expiries_error"))
    if failed and (message.metadata.num_delivered or 1) < MAX_DELIVERIES:
        await message.nak(delay=RETRY_DELAY)
    else:
        await message.ack()
