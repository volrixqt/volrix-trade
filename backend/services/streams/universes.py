from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from core.messaging.messaging import STREAMS_UPDATED
from core.scheduling.autologin import ist_date
from core.streams import Universe

from ...database import streams as queries
from ...database.session import SessionLocal, utcnow
from ...models import StreamUniverse
from ..updates import post_update

log = logging.getLogger("volrix.streams")

INDEX, FO, CUSTOM = "index", "fo", "custom"
FO_KEY = "FNO"
TIMEOUT = 20
NSE_REFERER = "/market-data/live-equity-market"
CUSTOM_KEY = re.compile(r"custom-[0-9a-f]{8}")
INSTRUMENT_KEY = re.compile(r"NSE_EQ:\d{1,9}")


@dataclass(frozen=True)
class IndexList:
    key: str
    name: str
    file: str
    nse_symbol: str
    minimum: int


INDEX_LISTS = (
    IndexList("NIFTY50", "NIFTY 50", "ind_nifty50list.csv", "NIFTY 50", 45),
    IndexList("NIFTYNEXT50", "NIFTY NEXT 50", "ind_niftynext50list.csv", "NIFTY NEXT 50", 45),
    IndexList("NIFTY100", "NIFTY 100", "ind_nifty100list.csv", "NIFTY 100", 90),
    IndexList("NIFTY200", "NIFTY 200", "ind_nifty200list.csv", "NIFTY 200", 180),
    IndexList("NIFTY500", "NIFTY 500", "ind_nifty500list.csv", "NIFTY 500", 450),
    IndexList("NIFTYBANK", "NIFTY BANK", "ind_niftybanklist.csv", "NIFTY BANK", 10),
    IndexList("NIFTYFINSERVICE", "NIFTY FIN SERVICE", "ind_niftyfinancelist.csv", "NIFTY FIN SERVICE", 15),
    IndexList(
        "NIFTYMIDSELECT", "NIFTY MIDCAP SELECT", "ind_niftymidcapselect_list.csv", "NIFTY MID SELECT", 20
    ),
)
FO_NAME = "All F&O stocks"
FO_MINIMUM = 100
BUILT_IN = {item.key: item.name for item in INDEX_LISTS} | {FO_KEY: FO_NAME}


class FetchFailed(Exception):
    pass


def parse_constituents_csv(text: str) -> list[str]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if not reader.fieldnames or "Symbol" not in [f.strip() for f in reader.fieldnames]:
        raise FetchFailed("The constituents file has no Symbol column.")
    symbols = []
    for row in reader:
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        symbol = row.get("Symbol", "").upper()
        if symbol and not symbol.startswith("DUMMY"):
            symbols.append(symbol)
    return list(dict.fromkeys(symbols))


def parse_index_json(text: str) -> list[str]:
    rows = _json(text).get("data", {})
    rows = rows.get("data") if isinstance(rows, dict) else None
    if not isinstance(rows, list):
        raise FetchFailed("NSE returned no constituents.")
    symbols = [
        str(row.get("symbol") or "").strip().upper()
        for row in rows
        if isinstance(row, dict) and row.get("priority", 0) == 0
    ]
    return list(dict.fromkeys(s for s in symbols if s and not s.startswith("DUMMY")))


def parse_underlyings_json(text: str) -> list[str]:
    data = _json(text).get("data", {})
    rows = data.get("UnderlyingList") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise FetchFailed("NSE returned no F&O underlyings.")
    symbols = [str(row.get("symbol") or "").strip().upper() for row in rows if isinstance(row, dict)]
    return list(dict.fromkeys(s for s in symbols if s and not s.endswith("NSETEST")))


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        raise FetchFailed("NSE didn't return JSON.") from None
    if not isinstance(value, dict):
        raise FetchFailed("NSE returned an unexpected answer.")
    return value


@dataclass
class Fetched:
    key: str
    symbols: list[str] = field(default_factory=list)
    source: str | None = None
    error: str | None = None
    note: str | None = None


class Fetcher:
    def __init__(self, urls: dict[str, str], session_factory: Callable[[], Any] | None = None):
        self.urls = urls
        self.session_factory = session_factory or _browser_session

    async def fetch_all(self, master_fo: Callable[[], list[str]]) -> dict[str, Fetched]:
        out: dict[str, Fetched] = {}
        async with self.session_factory() as session:
            warmed = False
            for item in INDEX_LISTS:
                url = f"{self.urls['niftyindices']}/{item.file}"
                try:
                    symbols = parse_constituents_csv(await self._get(session, url))
                    _check(symbols, item.minimum)
                    out[item.key] = Fetched(item.key, symbols, url)
                    continue
                except FetchFailed as exc:
                    first = f"niftyindices.com: {exc}"
                if not warmed:
                    await self._warm(session)
                    warmed = True
                url = self._nse_index_url(item.nse_symbol)
                try:
                    symbols = parse_index_json(await self._get(session, url, nse=True))
                    _check(symbols, item.minimum)
                    out[item.key] = Fetched(item.key, symbols, url, note=first)
                except FetchFailed as exc:
                    out[item.key] = Fetched(item.key, error=f"{first}; nseindia.in: {exc}")
            if not warmed:
                await self._warm(session)
            url = f"{self.urls['nse']}/api/underlying-information"
            try:
                symbols = parse_underlyings_json(await self._get(session, url, nse=True))
                _check(symbols, FO_MINIMUM)
                out[FO_KEY] = Fetched(FO_KEY, symbols, url)
            except FetchFailed as exc:
                try:
                    symbols = master_fo()
                except Exception as fallback:
                    symbols, reason = [], str(fallback)
                else:
                    reason = None
                if symbols:
                    out[FO_KEY] = Fetched(FO_KEY, symbols, "instrument master", note=f"nseindia.in: {exc}")
                else:
                    out[FO_KEY] = Fetched(FO_KEY, error=f"nseindia.in: {exc}; instrument master: {reason}")
        return out

    def _nse_index_url(self, symbol: str) -> str:
        query = urlencode({"functionName": "getIndicesData", "symbol": symbol})
        return f"{self.urls['nse']}/api/NextApi/apiClient/marketWatchApi?{query}"

    async def _warm(self, session) -> None:
        try:
            await session.get(f"{self.urls['nse']}/", timeout=TIMEOUT)
        except Exception:
            pass

    async def _get(self, session, url: str, *, nse: bool = False) -> str:
        headers = {"Referer": self.urls["nse"] + NSE_REFERER} if nse else None
        try:
            response = await session.get(url, headers=headers, timeout=TIMEOUT)
        except Exception as exc:
            raise FetchFailed(f"couldn't connect ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise FetchFailed(f"HTTP {response.status_code}")
        return response.text


def _browser_session():
    from curl_cffi.requests import AsyncSession

    return AsyncSession(impersonate="chrome")


def _check(symbols: list[str], minimum: int) -> None:
    if len(symbols) < minimum:
        raise FetchFailed(f"only {len(symbols)} symbols, expected at least {minimum}")


class Universes:
    def __init__(
        self,
        urls: dict[str, str],
        master_fo: Callable[[], list[str]],
        fetcher: Fetcher | None = None,
        publish: Callable[[str, dict], Awaitable[None]] | None = None,
    ):
        self.fetcher = fetcher or Fetcher(urls)
        self.master_fo = master_fo
        self.publish = publish
        self.lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self.lock.locked()

    async def refresh(
        self, *, only_if_stale: bool = False, reason: str = "manual"
    ) -> dict[str, Fetched] | None:
        async with self.lock:
            if only_if_stale and await fresh_today():
                log.info("Stock lists are already up to date (%s)", reason)
                return None
            results = await self.fetcher.fetch_all(lambda: self.master_fo())
            async with SessionLocal() as db:
                await store(db, results)
                await db.commit()
            ok = sum(1 for r in results.values() if not r.error)
            log.info("Stock lists refreshed: %d of %d (%s)", ok, len(results), reason)
        if ok and self.publish is not None:
            await self.publish(STREAMS_UPDATED, {"at": utcnow().isoformat()})
        return results


async def fresh_today(now: datetime | None = None) -> bool:
    now = now or utcnow()
    async with SessionLocal() as db:
        rows = await queries.universes_not_of_kind(db, CUSTOM)
    fetched = {row.key: row.fetched_at for row in rows}
    return all(fetched.get(key) and ist_date(fetched[key]) == ist_date(now) for key in BUILT_IN)


async def store(db: AsyncSession, results: dict[str, Fetched]) -> None:
    now = utcnow()
    existing = {row.key: row for row in await queries.universes(db)}
    failed, fallbacks = [], []
    for key, name in BUILT_IN.items():
        result = results.get(key) or Fetched(key, error="not fetched")
        row = existing.get(key)
        if row is None:
            row = StreamUniverse(
                key=key,
                name=name,
                kind=FO if key == FO_KEY else INDEX,
                symbols=[],
                created_at=now,
                updated_at=now,
            )
            queries.add_universe(db, row)
        row.name = name
        row.last_attempt_at = now
        if result.error:
            row.last_error = result.error
            failed.append((name, result.error, len(row.symbols or [])))
        else:
            row.symbols = result.symbols
            row.source = result.source
            row.fetched_at = now
            row.last_error = None
            if result.note:
                fallbacks.append((name, result.note, row.source))
        row.updated_at = now
    if failed:
        lines = [
            f"{name}: {error}" + (f" (keeping the last {count} symbols)" if count else " (no earlier copy)")
            for name, error, count in failed
        ]
        await post_update(
            db,
            level="warning",
            category="streams",
            title=f"Stock lists: {len(failed)} couldn't be refreshed",
            message="\n".join(lines),
            dedupe_key="streams:universes:failed",
            cooldown=3600,
        )
    if fallbacks:
        await post_update(
            db,
            level="info",
            category="streams",
            title=f"Stock lists: {len(fallbacks)} came from a fallback source",
            message="\n".join(f"{name} from {source}. {note}" for name, note, source in fallbacks),
            dedupe_key="streams:universes:fallback",
            cooldown=3600,
        )


def as_universe(row: StreamUniverse) -> Universe:
    symbols = tuple(row.symbols or ())
    if row.kind == CUSTOM:
        return Universe(row.key, row.name, keys=symbols)
    return Universe(row.key, row.name, symbols=symbols)


def new_custom_key() -> str:
    return f"custom-{secrets.token_hex(4)}"


async def handle_job(universes: Universes, message) -> None:
    from core.messaging.messaging import decode

    payload = decode(message.data)
    try:
        await universes.refresh(
            only_if_stale=bool(payload.get("only_if_stale")), reason=str(payload.get("reason") or "job")
        )
    finally:
        await message.ack()
