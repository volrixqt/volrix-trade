from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from brokers.shared.history import PUBLIC_HISTORY
from core.catalog.delta_products import DeltaProducts, is_delta_key
from core.catalog.instruments import Instrument
from core.marketdata import store as live_store
from core.marketdata.history import (
    BACKFILL_NO_ACCOUNT,
    FUTURE,
    KIND_OF_TYPE,
    OPTION,
    SPOT,
    HistoryPlan,
    WorkItem,
    calendar_segment,
)
from core.marketdata.plan import PlanAccount
from core.marketdata.plan_inputs import Source
from core.marketdata.ticks import split_key
from core.scheduling.market_calendar import IST, Calendar, session_end
from core.streams.delta import INDEX_INSTRUMENTS
from core.streams.delta import index_key as delta_index_key

from ..config.store import INPUTS_PATIENCE
from ..database.files import catalog as current_catalog
from ..database.files import delta_products
from ..nats.inputs import InputsUnavailable
from ..plan.plan import PUBLIC_SOURCES, Outcome, broker_tokens, delta_details, prepare_spool

log = logging.getLogger("volrix.history.backfill")

MAX_KEYS = 20_000
KIND_RANK = {SPOT: 0, FUTURE: 1, "equity": 2, OPTION: 3}
NO_ACCOUNT = BACKFILL_NO_ACCOUNT
BEFORE_SESSION = "Nothing to fetch: the stream started before the session."
CLOSED = "The market is closed today."
UNKNOWN = "Not in today's instrument lists."
HISTORY_OFF = "Downloading history is off."


@dataclass(frozen=True)
class Wanted:
    key: str
    start: int
    until: int


def parse_keys(raw: Any) -> list[Wanted]:
    out: dict[str, Wanted] = {}
    for entry in raw if isinstance(raw, list) else []:
        try:
            key, start, until = entry
            key = str(key).strip().upper()
            split_key(key)
            wanted = Wanted(key, int(start), int(until))
        except (TypeError, ValueError):
            continue
        if wanted.until > wanted.start:
            found = out.get(key)
            out[key] = (
                wanted
                if found is None
                else Wanted(key, min(found.start, wanted.start), max(found.until, wanted.until))
            )
    return list(out.values())[:MAX_KEYS]


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def session_bounds(calendar: Calendar, segment: str, day: date) -> tuple[int, int] | None:
    resolved = calendar.day(segment, day)
    if not resolved.open or not resolved.sessions:
        return None
    first = ms(datetime.combine(day, resolved.sessions[0].start, IST))
    return first, ms(session_end(day, resolved.sessions[-1]))


def find_instruments(
    keys: list[str], catalog, products: DeltaProducts | None
) -> dict[str, Instrument | None]:
    listed = [k for k in keys if k not in INDEX_INSTRUMENTS and not is_delta_key(k)]
    rows = catalog.get_many(listed) if catalog is not None and listed else {}
    found: dict[str, Instrument | None] = {}
    for key in keys:
        if key in INDEX_INSTRUMENTS:
            found[key] = INDEX_INSTRUMENTS[key]
        elif is_delta_key(key):
            found[key] = products.instrument(key) if products is not None else None
        else:
            found[key] = rows.get(key.strip().upper())
    return found


def underlying_key(instrument: Instrument, catalog) -> str | None:
    if instrument.segment in ("DELTA_FO", "DELTA_INDEX"):
        try:
            return delta_index_key(instrument.name)
        except KeyError:
            return None
    if catalog is None:
        return None
    found = catalog.underlyings.get((instrument.segment, instrument.name))
    return found.underlying_key if found is not None else None


def priority(
    instruments: Sequence[tuple[Instrument, str]],
    prices: Mapping[str, Decimal],
    catalog=None,
    first: Set[str] = frozenset(),
) -> list[str]:
    chains: dict[tuple[str, str, Any], list[Instrument]] = {}
    for instrument, kind in instruments:
        if kind == OPTION and instrument.strike is not None:
            chains.setdefault((instrument.segment, instrument.name, instrument.expiry), []).append(instrument)
    position: dict[str, int] = {}
    for chain in chains.values():
        strikes = sorted({i.strike for i in chain})
        under = underlying_key(chain[0], catalog)
        atm = prices.get(under) if under else None
        if atm is None:
            atm = strikes[len(strikes) // 2]
        ranked = sorted(strikes, key=lambda strike: (abs(strike - atm), strike))
        place = {strike: n for n, strike in enumerate(ranked)}
        for instrument in chain:
            position[instrument.key] = place[instrument.strike]

    def order(entry: tuple[Instrument, str]) -> tuple:
        instrument, kind = entry
        return (
            instrument.key not in first,
            KIND_RANK.get(kind, len(KIND_RANK)),
            position.get(instrument.key, 0),
            instrument.expiry or date.min,
            instrument.name,
            instrument.key,
        )

    return [instrument.key for instrument, _ in sorted(instruments, key=order)]


async def underlying_prices(redis, keys: set[str], day: date) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    if redis is None or not keys:
        return out
    for key in sorted(keys):
        try:
            candle = await live_store.latest(redis, key, day)
        except Exception:
            return out
        if candle is not None:
            out[key] = Decimal(candle.close) / 100
    return out


async def strategy_keys(redis, day: date) -> set[str]:
    if redis is None:
        return set()
    try:
        return await live_store.backfill_first(redis, day)
    except Exception:
        return set()


def build_items(
    wanted: Sequence[Wanted],
    instruments: Mapping[str, Instrument | None],
    calendar: Calendar,
    day: date,
    brokers: Sequence[str],
    history: bool,
) -> tuple[list[tuple[Instrument, str, WorkItem]], dict[str, tuple[int, int, int]], list[list[str]]]:
    items: list[tuple[Instrument, str, WorkItem]] = []
    windows: dict[str, tuple[int, int, int]] = {}
    skipped: list[list[str]] = []
    bounds: dict[str, tuple[int, int] | None] = {}
    for entry in wanted:
        if not history:
            skipped.append([entry.key, HISTORY_OFF])
            continue
        instrument = instruments.get(entry.key)
        kind = KIND_OF_TYPE.get(instrument.instrument_type) if instrument is not None else None
        if instrument is None or kind is None:
            skipped.append([entry.key, UNKNOWN])
            continue
        segment = calendar_segment(entry.key)
        if segment not in bounds:
            bounds[segment] = session_bounds(calendar, segment, day) if segment in calendar.hours else None
        found = bounds[segment]
        if found is None:
            skipped.append([entry.key, CLOSED])
            continue
        first, last = found
        until = min(entry.until, last)
        if until <= first:
            skipped.append([entry.key, BEFORE_SESSION])
            continue
        tokens = broker_tokens(instrument, brokers)
        if not tokens:
            skipped.append([entry.key, NO_ACCOUNT])
            continue
        windows[entry.key] = (first, min(max(entry.start, first), until), until)
        items.append(
            (
                instrument,
                kind,
                WorkItem(
                    key=entry.key,
                    symbol=instrument.display_name or instrument.symbol,
                    kind=kind,
                    start=day,
                    end=day,
                    lot_size=int(instrument.lot_size or 0),
                    tokens=tokens,
                ),
            )
        )
    return items, windows, skipped


class BackfillPlanMixin:
    async def backfill_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.jobs.track("backfill plan", str(payload.get("reason") or "") or None) as job:
            try:
                reply = await self.plan_backfill(payload)
            except InputsUnavailable as exc:
                reply = {"ok": False, "error": str(exc)}
            job.update(
                keys=len(payload.get("keys") or []),
                items=reply.get("items"),
                skipped=len(reply.get("skipped") or []),
            )
        log.info(
            "Backfill plan (%s): %d key(s), %s item(s), %d skipped in %.1f s",
            job["reason"],
            job["keys"],
            job["items"],
            job["skipped"],
            job["seconds"],
        )
        return reply

    async def plan_backfill(self, payload: dict[str, Any]) -> dict[str, Any]:
        wanted = parse_keys(payload.get("keys"))
        if not wanted:
            return {"ok": True, "file": None, "items": 0, "skipped": [], "warnings": []}
        try:
            catalog = await asyncio.to_thread(current_catalog)
        except Exception:
            catalog = None
        products: DeltaProducts | None = await asyncio.to_thread(delta_products)
        now = datetime.now(UTC)
        day = now.astimezone(IST).date()
        inputs = await self.fetch_inputs(INPUTS_PATIENCE)
        settings = inputs.settings
        calendar = self.calendar_of(inputs)
        order = [s for s in inputs.sources if s.broker not in PUBLIC_HISTORY]
        active = [s for s in order if s.logged_in]
        warnings = [f"{s.label} isn't logged in, so it isn't used." for s in order if not s.logged_in]
        instruments = await asyncio.to_thread(find_instruments, [w.key for w in wanted], catalog, products)
        if any(is_delta_key(w.key) for w in wanted):
            for broker, (number, label) in PUBLIC_SOURCES.items():
                active.append(Source(number, broker, label, True))
        brokers = list(dict.fromkeys(s.broker for s in active))
        items, windows, skipped = build_items(wanted, instruments, calendar, day, brokers, settings.history)
        if not items:
            return {"ok": True, "file": None, "items": 0, "skipped": skipped, "warnings": warnings}
        unders = {u for i, _, _ in items if (u := underlying_key(i, catalog))}
        prices = await underlying_prices(self.redis, unders, day)
        first = await strategy_keys(self.redis, day)
        ranked = priority([(i, kind) for i, kind, _ in items], prices, catalog, first)
        by_key = {item.key: item for _, _, item in items}
        work, _ = delta_details(Outcome(items=[by_key[key] for key in ranked]), products)
        history = HistoryPlan(
            id=secrets.token_hex(6),
            built_at=now.isoformat(timespec="seconds"),
            reason=f"backfill {str(payload.get('reason') or '')}"[:80],
            open_interest=settings.open_interest,
            accounts=[PlanAccount(s.id, s.broker, s.label) for s in active],
            items=work,
            warnings=warnings,
            windows=windows,
        )
        name = f"plan-{history.id}.json.gz"
        await asyncio.to_thread(prepare_spool, self.spool)
        await asyncio.to_thread(history.write, self.spool / name)
        return {
            "ok": True,
            "id": history.id,
            "file": name,
            "items": len(work),
            "skipped": skipped,
            "warnings": warnings,
        }
