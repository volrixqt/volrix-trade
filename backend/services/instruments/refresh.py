from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import BinaryIO

import httpx
from socksio import SOCKSError
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.network.route import UNREADABLE, Route
from brokers.shared.base import IST
from core.catalog import delta_products
from core.catalog.instruments import (
    CURRENT_LINK,
    INSTRUMENTS_FILE,
    PRIMARY,
    current_dir,
    instruments_root,
    symbols_file,
)
from core.messaging.messaging import INSTRUMENTS_UPDATED

from ...database import contract_overrides as override_queries
from ...database import instruments as queries
from ...database.session import ReadSessionLocal, SessionLocal, read_session, utcnow
from ...models import InstrumentSource
from ..updates import post_update
from . import normalise

log = logging.getLogger("volrix.instruments")

SOURCE_NAMES = {
    "angelone": "Angel One",
    "kite": "Zerodha Kite",
    "fyers": "FYERS",
    "fivepaisa": "5paisa",
    "pocketful": "Pocketful",
    "upstox": "Upstox",
    "arrow": "Arrow",
    "nubra": "Nubra",
    "kotak": "Kotak Neo",
    "delta": "Delta Exchange",
}
SOURCES = tuple(SOURCE_NAMES)
NEEDS_LOGIN = {
    "arrow": "Log in to an Arrow account to download Arrow's instrument file.",
    "nubra": "Log in to a Nubra account to download Nubra's instrument list.",
    "kotak": "Log in to a Kotak Neo account to download Kotak Neo's scrip master.",
}
PUBLISHED_AT = {"arrow": dt_time(8, 0)}
DAY_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")

ATTEMPTS = 3
BACKOFF_SECONDS = (2, 6)
TIMEOUT = httpx.Timeout(60, connect=15)
CHUNK = 1 << 20
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024 * 1024
REDIRECTS = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 5
GZIP_MAGIC = b"\x1f\x8b"
DELTA = "delta"
KOTAK = "kotak"
KOTAK_FILE = re.compile(r"([a-z_]+?)(?:-v(\d+))?\.csv")
MAX_PAGES = 50


def today_ist(now: datetime | None = None) -> date:
    return (now or utcnow()).astimezone(IST).date()


@dataclass(frozen=True)
class RemoteFile:
    name: str
    url: str
    kind: str

    @property
    def raw_name(self) -> str:
        return f"{self.name}.{self.kind}.gz"


def remote_files(source: str, urls: dict[str, str], day: date | None = None) -> list[RemoteFile]:
    if source in ("angelone", "upstox"):
        return [RemoteFile(source, urls[source], "json")]
    if source == "fyers":
        return [
            RemoteFile(f"fyers_{segment}", urls["fyers"].replace("{segment}", segment), "csv")
            for segment in normalise.FYERS_FILES
        ]
    if source == "pocketful":
        return [RemoteFile("pocketful", urls["pocketful"], "zip")]
    if source == "nubra":
        on = (day or today_ist()).isoformat()
        return [
            RemoteFile(
                f"nubra_{exchange}",
                urls["nubra"].replace("{date}", on).replace("{exchange}", exchange),
                "json",
            )
            for exchange in normalise.NUBRA_EXCHANGES
        ]
    return [RemoteFile(source, urls[source], "csv")]


class DownloadError(Exception):
    pass


class TooLarge(DownloadError):
    pass


def megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):,.0f} MB"


def same_origin(one: httpx.URL, other: httpx.URL) -> bool:
    return (one.scheme, one.host, one.port) == (other.scheme, other.host, other.port)


@contextmanager
def opened(client: httpx.Client, url: str, plain: httpx.Client | None = None) -> Iterator[httpx.Response]:
    if plain is None:
        with client.stream("GET", url) as response:
            yield response
        return
    origin = httpx.URL(url)
    target = origin
    for _ in range(MAX_REDIRECTS + 1):
        with client.stream("GET", target) as response:
            location = response.headers.get("location")
            if response.status_code not in REDIRECTS or not location:
                yield response
                return
            target = response.url.join(location)
        if not same_origin(target, origin):
            log.info("%s redirected to %s; asking it without the account's headers", origin.host, target.host)
            with plain.stream("GET", target) as response:
                yield response
            return
    raise DownloadError(f"{origin.host} redirected more than {MAX_REDIRECTS} times.")


def read_limited(response: httpx.Response, limit: int) -> bytes:
    parts = []
    size = 0
    for chunk in response.iter_bytes(CHUNK):
        size += len(chunk)
        if size > limit:
            raise TooLarge(f"{response.url.host} sent more than {megabytes(limit)}; the download was stopped.")
        parts.append(chunk)
    return b"".join(parts)


def _has_products(body: dict) -> bool:
    return isinstance(body.get("result"), list)


def _get_json(
    client: httpx.Client,
    url: str,
    sleep,
    valid: Callable[[dict], bool] = _has_products,
    missing: str = "the answer had no product list",
    plain: httpx.Client | None = None,
) -> tuple[dict, int]:
    last = "no attempt"
    for attempt in range(ATTEMPTS):
        if attempt:
            sleep(BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)])
        try:
            with opened(client, url, plain) as response:
                status_code = response.status_code
                content = read_limited(response, MAX_JSON_BYTES) if status_code == 200 else b""
        except httpx.HTTPError as exc:
            last = type(exc).__name__.replace("Error", " error").replace("Exception", " error").strip()
            continue
        if status_code != 200:
            last = f"HTTP {status_code}"
            if 400 <= status_code < 500 and status_code not in (408, 429):
                break
            continue
        try:
            body = json.loads(content)
        except ValueError:
            last = "the answer wasn't JSON"
            continue
        if not isinstance(body, dict) or not valid(body):
            last = missing
            continue
        return body, len(content)
    raise DownloadError(f"Couldn't download from {httpx.URL(url).host} ({last}) after {ATTEMPTS} tries.")


def fetch_products(client: httpx.Client, url: str, *, sleep=time.sleep) -> tuple[list[dict], int]:
    items: list[dict] = []
    raw = 0
    page = httpx.URL(url)
    for _ in range(MAX_PAGES):
        body, size = _get_json(client, str(page), sleep)
        raw += size
        items.extend(item for item in body["result"] if isinstance(item, dict))
        meta = body.get("meta")
        after = meta.get("after") if isinstance(meta, dict) else None
        if not after:
            return items, raw
        page = httpx.URL(url).copy_merge_params({"after": str(after)})
    raise DownloadError(f"{httpx.URL(url).host} sent more than {MAX_PAGES} pages of products.")


def product_changes(old: delta_products.DeltaProducts | None, new: list[delta_products.DeltaProduct]):
    if old is None:
        return None
    fresh = {p.product_id: p for p in new}
    return normalise.Changes(
        new=sum(1 for pid in fresh if pid not in old.products),
        expired=sum(1 for pid in old.products if pid not in fresh),
        renamed=sum(
            1 for pid, p in fresh.items() if pid in old.products and old.products[pid].symbol != p.symbol
        ),
    )


def build_delta(data_dir: Path, url: str, day: date, *, sleep=time.sleep) -> SourceResult:
    started = time.monotonic()
    result = SourceResult(DELTA)
    root = delta_products.products_root(data_dir)
    target = delta_products.products_path(data_dir)
    try:
        with httpx.Client(
            timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": "volrix-trade"}
        ) as client:
            items, result.raw_bytes = fetch_products(client, url, sleep=sleep)
        raw = root / "raw" / f"{day.isoformat()}.json.gz"
        raw.parent.mkdir(parents=True, exist_ok=True)
        tmp = delta_products.temporary(raw)
        try:
            with gzip.open(tmp, "wt", compresslevel=6) as out:
                json.dump(items, out)
            tmp.replace(raw)
        finally:
            tmp.unlink(missing_ok=True)
        result.gzip_bytes = raw.stat().st_size
        result.files = {DELTA: raw}
        products = [p for p in (delta_products.parse(item) for item in items) if p is not None]
        if not products:
            raise ValueError("the list had no live futures or options")
        result.source_rows, result.rows = len(items), len(products)
        result.changes = product_changes(delta_products.read(target), products)
        result.parquet_bytes = delta_products.write(target, products, utcnow(), day)
        result.ok = True
        _cleanup_raw(root / "raw", day)
    except DownloadError as exc:
        result.error = str(exc)
    except Exception as exc:
        log.exception("Delta Exchange product list could not be read")
        result.error = f"{SOURCE_NAMES[DELTA]}'s product list couldn't be read: {_short(exc)}"
    if not result.ok and target.is_file():
        result.error = f"{result.error} The last list stays in use."
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result


def listing(products: Iterable[delta_products.DeltaProduct]) -> dict[int, delta_products.DeltaProduct]:
    return {p.product_id: p for p in products}


def refresh_delta(data_dir: Path, url: str, *, sleep=time.sleep) -> normalise.Changes | None:
    target = delta_products.products_path(data_dir)
    old = delta_products.read(target)
    with httpx.Client(
        timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": "volrix-trade"}
    ) as client:
        items, _ = fetch_products(client, url, sleep=sleep)
    products = [p for p in (delta_products.parse(item) for item in items) if p is not None]
    if not products:
        raise ValueError("the list had no live futures or options")
    if old is not None and listing(old.products.values()) == listing(products):
        return None
    changes = product_changes(old, products) or normalise.Changes(new=len(products), expired=0, renamed=0)
    day = old.day if old is not None else today_ist()
    delta_products.write(target, products, utcnow(), day)
    return changes


async def follow_delta(refresher: Refresher, url: str | None, every: float) -> None:
    if not url or every <= 0:
        return
    while True:
        await asyncio.sleep(every)
        if refresher.running or not delta_products.products_path(refresher.data_dir).is_file():
            continue
        try:
            changes = await asyncio.to_thread(refresh_delta, refresher.data_dir, url)
        except Exception as exc:
            log.warning("Delta Exchange product list check failed: %s", _short(exc))
            continue
        if changes is None:
            continue
        log.info(
            "Delta Exchange product list changed: %d new, %d expired, %d renamed",
            changes.new,
            changes.expired,
            changes.renamed,
        )
        if refresher.publish is not None:
            await refresher.publish(
                INSTRUMENTS_UPDATED, {"date": today_ist().isoformat(), "sources": [DELTA], "intraday": True}
            )


def _cleanup_raw(raw_root: Path, day: date, keep_days: int = 30) -> None:
    cutoff = (day - timedelta(days=keep_days)).isoformat()
    for path in raw_root.glob("*.json.gz"):
        if path.name[:10] <= cutoff:
            path.unlink(missing_ok=True)


def _kotak_paths(body: dict) -> bool:
    data = body.get("data")
    return isinstance(data, dict) and isinstance(data.get("filesPaths"), list)


def kotak_files(
    client: httpx.Client, url: str, *, sleep=time.sleep, plain: httpx.Client | None = None
) -> list[RemoteFile]:
    body, _ = _get_json(client, url, sleep, _kotak_paths, "the answer had no file list", plain)
    found: dict[str, tuple[int, str]] = {}
    for path in body["data"]["filesPaths"]:
        if not isinstance(path, str):
            continue
        match = KOTAK_FILE.fullmatch(httpx.URL(path).path.rsplit("/", 1)[-1])
        if not match or match[1] not in normalise.KOTAK_FILES:
            continue
        version = int(match[2] or 0)
        if match[1] not in found or version > found[match[1]][0]:
            found[match[1]] = (version, path)
    if not found:
        raise DownloadError(f"{httpx.URL(url).host} listed no NSE, BSE or MCX scrip master file.")
    return [RemoteFile(f"{KOTAK}_{segment}", path, "csv") for segment, (_, path) in sorted(found.items())]


def _writer(path: Path, first: bytes) -> BinaryIO:
    if first.startswith(GZIP_MAGIC):
        return path.open("wb")
    return gzip.open(path, "wb", compresslevel=6)


def download(
    client: httpx.Client,
    url: str,
    dest: Path,
    *,
    sleep=time.sleep,
    plain: httpx.Client | None = None,
    limit: int = MAX_FILE_BYTES,
) -> tuple[int, int]:
    tmp = dest.with_name(f".{dest.name}.tmp")
    last = "no attempt"
    for attempt in range(ATTEMPTS):
        if attempt:
            sleep(BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)])
        raw = 0
        try:
            with opened(client, url, plain) as response:
                if response.status_code != 200:
                    last = f"HTTP {response.status_code}"
                    if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                        break
                    continue
                with ExitStack() as stack:
                    out = None
                    for chunk in response.iter_bytes(CHUNK):
                        raw += len(chunk)
                        if raw > limit:
                            stack.close()
                            tmp.unlink(missing_ok=True)
                            raise TooLarge(
                                f"{httpx.URL(url).host} sent more than {megabytes(limit)} for one file; the "
                                "download was stopped."
                            )
                        if out is None:
                            out = stack.enter_context(_writer(tmp, chunk))
                        out.write(chunk)
        except httpx.HTTPError as exc:
            last = type(exc).__name__.replace("Error", " error").replace("Exception", " error").strip()
            continue
        if raw == 0:
            last = "the file was empty"
            continue
        tmp.replace(dest)
        return raw, dest.stat().st_size
    tmp.unlink(missing_ok=True)
    host = httpx.URL(url).host
    raise DownloadError(f"Couldn't download from {host} ({last}) after {ATTEMPTS} tries.")


@dataclass
class SourceResult:
    source: str
    ok: bool = False
    error: str | None = None
    raw_bytes: int = 0
    gzip_bytes: int = 0
    parquet_bytes: int | None = None
    rows: int | None = None
    source_rows: int | None = None
    mismatches: int | None = None
    changes: normalise.Changes | None = None
    duration_ms: int = 0
    files: dict[str, Path] = field(default_factory=dict)


def day_dirs(root: Path) -> list[date]:
    if not root.is_dir():
        return []
    days = []
    for path in root.iterdir():
        if path.is_dir() and DAY_DIR.fullmatch(path.name):
            days.append(date.fromisoformat(path.name))
    return sorted(days)


def previous_day(root: Path, day: date) -> Path | None:
    for earlier in reversed(day_dirs(root)):
        if earlier < day and (root / earlier.isoformat() / INSTRUMENTS_FILE).is_file():
            return root / earlier.isoformat()
    return None


def is_fresh(
    data_dir: Path, day: date, sources: list[str], dates: dict[str, date | None] | None = None
) -> bool:
    if dates is not None and any((dates.get(source) or date.min) < day for source in sources):
        return False
    if DELTA in sources:
        products = delta_products.load(data_dir)
        if products is None or products.day < day:
            return False
        sources = [source for source in sources if source != DELTA]
        if not sources:
            return True
    folder = instruments_root(data_dir) / day.isoformat()
    if not (folder / INSTRUMENTS_FILE).is_file():
        return False
    return all((folder / symbols_file(source)).is_file() for source in sources)


def retriable(result: SourceResult) -> bool:
    needs = NEEDS_LOGIN.get(result.source)
    return not result.ok and not (needs and (result.error or "").startswith(needs))


def stale_sources(data_dir: Path, day: date, sources: list[str], dates: dict[str, date | None]) -> list[str]:
    stale = [source for source in sources if not is_fresh(data_dir, day, [source], dates)]
    if stale and PRIMARY in sources and PRIMARY not in stale:
        ready = (instruments_root(data_dir) / day.isoformat() / INSTRUMENTS_FILE).is_file()
        if not ready:
            stale.insert(0, PRIMARY)
    return stale


async def source_dates(sources: list[str]) -> dict[str, date | None]:
    async with ReadSessionLocal() as db:
        rows = {row.source: row for row in await queries.instrument_sources(db)}
    return {source: _files_date(rows.get(source)) for source in sources}


def _files_date(row: InstrumentSource | None) -> date | None:
    if row is None or row.last_success_at is None:
        return None
    if row.last_error_at is not None and row.last_error_at > row.last_success_at:
        return None
    return row.files_date


def point_current(root: Path, day: date) -> None:
    tmp = root / f".{CURRENT_LINK}.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(day.isoformat())
    os.replace(tmp, root / CURRENT_LINK)


def cleanup(root: Path, today: date, keep_days: int) -> list[str]:
    cutoff = today - timedelta(days=keep_days)
    current = current_dir(root.parent)
    removed = []
    for parent in (root, root / "raw"):
        for day in day_dirs(parent):
            path = parent / day.isoformat()
            if day <= cutoff and (current is None or path.resolve() != current):
                shutil.rmtree(path, ignore_errors=True)
                removed.append(str(path.relative_to(root)))
    return removed


@dataclass(frozen=True)
class Access:
    headers: dict[str, str]
    route: Route | None = None


def _routed(route: Route | None) -> httpx.HTTPTransport | None:
    return None if route is None else httpx.HTTPTransport(proxy=route.proxy, trust_env=False)


def _download_source(
    source: str,
    urls: dict[str, str],
    raw_dir: Path,
    headers: dict[str, str] | None = None,
    day: date | None = None,
    route: Route | None = None,
) -> SourceResult:
    started = time.monotonic()
    result = SourceResult(source)
    if source in NEEDS_LOGIN and not headers:
        result.error = NEEDS_LOGIN[source]
        return result
    files: list[RemoteFile] = []
    agent = {"User-Agent": "volrix-trade"}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=True, headers=agent) as plain:
            if source == KOTAK:
                with httpx.Client(
                    timeout=TIMEOUT,
                    follow_redirects=False,
                    headers={**agent, **(headers or {})},
                    transport=_routed(route),
                    trust_env=route is None,
                ) as listing:
                    files = kotak_files(listing, urls[KOTAK], plain=plain)
                headers = None
            else:
                files = remote_files(source, urls, day)
            with ExitStack() as stack:
                client, redirected = plain, None
                if headers:
                    client = stack.enter_context(
                        httpx.Client(
                            timeout=TIMEOUT,
                            follow_redirects=False,
                            headers={**agent, **headers},
                            transport=_routed(route),
                            trust_env=route is None,
                        )
                    )
                    redirected = plain
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(files)))
                sizes = list(
                    pool.map(
                        lambda f: download(client, f.url, raw_dir / f.raw_name, plain=redirected), files
                    )
                )
    except DownloadError as exc:
        result.error = str(exc)
    except SOCKSError:
        result.error = route.failure(UNREADABLE) if route else "The proxy's answer couldn't be read."
    else:
        result.raw_bytes = sum(raw for raw, _ in sizes)
        result.gzip_bytes = sum(stored for _, stored in sizes)
        result.files = {f.name: raw_dir / f.raw_name for f in files}
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result


def build_day(
    data_dir: Path,
    day: date,
    sources: list[str],
    urls: dict[str, str],
    keep_days: int = 30,
    headers: dict[str, dict[str, str]] | None = None,
    overrides: Iterable[normalise.Override] = (),
    routes: dict[str, Route] | None = None,
) -> dict[str, SourceResult]:
    master_sources = [source for source in sources if source != DELTA]
    with ThreadPoolExecutor(max_workers=1) as side:
        delta = side.submit(build_delta, data_dir, urls[DELTA], day) if DELTA in sources else None
        results = (
            _build_master(data_dir, day, master_sources, urls, keep_days, headers, list(overrides), routes)
            if master_sources
            else {}
        )
        if delta is not None:
            results[DELTA] = delta.result()
    return {source: results[source] for source in sources}


def _build_master(
    data_dir: Path,
    day: date,
    master_sources: list[str],
    urls: dict[str, str],
    keep_days: int,
    headers: dict[str, dict[str, str]] | None,
    overrides: list[normalise.Override],
    routes: dict[str, Route] | None = None,
) -> dict[str, SourceResult]:
    root = instruments_root(data_dir)
    folder, raw_dir = root / day.isoformat(), root / "raw" / day.isoformat()
    raw_dir.mkdir(parents=True, exist_ok=True)
    base = base_dir(folder)
    previous = previous_day(root, day)
    previous = source_dir(previous) if previous is not None else None

    with ThreadPoolExecutor(max_workers=len(master_sources)) as pool:
        results = dict(
            zip(
                master_sources,
                pool.map(
                    lambda s: _download_source(
                        s, urls, raw_dir, (headers or {}).get(s), day, (routes or {}).get(s)
                    ),
                    master_sources,
                ),
                strict=True,
            )
        )

    con = normalise.connect(root / ".duckdb-tmp")
    try:
        primary_ready = _build_primary(con, results.get(PRIMARY), base, previous)
        for source in master_sources:
            if source == PRIMARY:
                continue
            result = results[source]
            if not primary_ready:
                result.ok, result.error = (
                    False,
                    result.error or "Skipped: Angel One's master is needed first.",
                )
                continue
            _build_broker(con, result, base, previous)
        if primary_ready:
            _lower_limits(con, base)
        if (base / INSTRUMENTS_FILE).is_file():
            with PUBLISHING:
                normalise.publish(con, base, folder, overrides)
    finally:
        con.close()

    if (folder / INSTRUMENTS_FILE).is_file():
        point_current(root, day)
    else:
        shutil.rmtree(folder, ignore_errors=True)
    removed = cleanup(root, day, keep_days)
    if removed:
        log.info("Removed old instrument folders: %s", ", ".join(removed))
    return results


BASE_DIR = "base"
PUBLISHING = threading.Lock()


def base_dir(folder: Path) -> Path:
    base = folder / BASE_DIR
    fresh = not (base / INSTRUMENTS_FILE).is_file() and (folder / INSTRUMENTS_FILE).is_file()
    base.mkdir(parents=True, exist_ok=True)
    if fresh:
        for path in folder.glob("*.parquet"):
            if path.name == INSTRUMENTS_FILE or path.name.startswith("symbols_"):
                shutil.copyfile(path, base / path.name)
    return base


def _day_name(folder: Path) -> str:
    return folder.parent.name if folder.name == BASE_DIR else folder.name


def source_dir(folder: Path) -> Path:
    base = folder / BASE_DIR
    return base if (base / INSTRUMENTS_FILE).is_file() else folder


async def load_overrides(db: AsyncSession | None = None) -> list[normalise.Override]:
    if db is None:
        async with ReadSessionLocal() as own:
            return await load_overrides(own)
    return [
        normalise.Override(
            segment=row.segment,
            underlying=row.underlying,
            kind=row.kind,
            expiry=row.expiry,
            onward=row.onward,
            lot_size=row.lot_size,
            max_order_qty=row.max_order_qty,
        )
        for row in await override_queries.all_overrides(db)
    ]


def apply_overrides(data_dir: Path, overrides: Iterable[normalise.Override]) -> int | None:
    folder = current_dir(data_dir)
    if folder is None:
        return None
    with PUBLISHING:
        base = base_dir(folder)
        con = normalise.connect(instruments_root(data_dir) / ".duckdb-tmp")
        try:
            return normalise.publish(con, base, folder, overrides)
        finally:
            con.close()


def _lower_limits(con, folder: Path) -> None:
    try:
        lowered = normalise.lower_limits(con, [folder / symbols_file(b) for b in normalise.FREEZE_CHECKED])
        if lowered:
            normalise.write_instruments(con, folder / INSTRUMENTS_FILE)
            log.warning("Lowered the largest order of %d contracts to a broker's smaller limit", lowered)
    except Exception:
        log.exception("Broker limits could not be applied; keeping Angel One's")


def _timed(result: SourceResult, started: float) -> None:
    result.duration_ms += int((time.monotonic() - started) * 1000)


def _build_primary(con, result: SourceResult | None, folder: Path, previous: Path | None) -> bool:
    existing = folder / INSTRUMENTS_FILE
    if result is None or not result.files:
        if existing.is_file():
            normalise.use_existing_instruments(con, existing)
            return True
        return False
    started = time.monotonic()
    try:
        result.source_rows = normalise.load_primary(con, result.files["angelone"])
        rows = normalise.count(con, "SELECT count(*) FROM instruments")
        if rows == 0:
            raise ValueError("Angel One's file had no instruments in NSE, BSE or MCX.")
        result.changes = normalise.changes(con, "instruments", previous and previous / INSTRUMENTS_FILE)
        parquet = normalise.write_instruments(con, existing)
        normalise.stage_primary_symbols(con)
        result.mismatches = normalise.build_symbols(con, PRIMARY)
        parquet += normalise.write_symbols(con, folder / symbols_file(PRIMARY))
    except Exception as exc:
        log.exception("Angel One master could not be read")
        result.error = f"Angel One's file couldn't be read: {_short(exc)}"
        _timed(result, started)
        if existing.is_file():
            normalise.use_existing_instruments(con, existing)
            return True
        return False
    result.ok, result.rows, result.parquet_bytes = True, rows, parquet
    _timed(result, started)
    return True


class EmptyList(ValueError):
    pass


def _build_broker(con, result: SourceResult, folder: Path, previous: Path | None) -> None:
    source = result.source
    out = folder / symbols_file(source)
    prev_file = previous / symbols_file(source) if previous else None
    started = time.monotonic()
    missing: list[str] = []
    if result.files:
        try:
            if source == "kite":
                result.source_rows = normalise.stage_kite(con, result.files["kite"])
            elif source == "fyers":
                raws = {name.removeprefix("fyers_"): path for name, path in result.files.items()}
                result.source_rows = normalise.stage_fyers(con, raws)
            elif source == "fivepaisa":
                result.source_rows = normalise.stage_fivepaisa(con, result.files["fivepaisa"])
            elif source == "pocketful":
                result.source_rows = normalise.stage_pocketful(con, result.files["pocketful"])
                missing = normalise.missing_segments(con, normalise.POCKETFUL_FILES.values())
            elif source == "upstox":
                result.source_rows = normalise.stage_upstox(con, result.files["upstox"])
            elif source == "arrow":
                result.source_rows = normalise.stage_arrow(con, result.files["arrow"])
            elif source == "nubra":
                raws = {name.removeprefix("nubra_"): path for name, path in result.files.items()}
                result.source_rows = normalise.stage_nubra(con, raws)
            elif source == KOTAK:
                raws = {name.removeprefix("kotak_"): path for name, path in result.files.items()}
                result.source_rows = normalise.stage_kotak(con, raws)
            result.mismatches = normalise.build_symbols(con, source)
            carried = bool(missing and prev_file is not None and prev_file.is_file())
            if carried:
                normalise.carry_segments(con, prev_file, missing)
            rows = normalise.count(con, "SELECT count(*) FROM symbols")
            if rows == 0 and result.source_rows == 0:
                raise EmptyList(
                    f"it's empty: {SOURCE_NAMES[source]} may not have published today's list yet. "
                    "The next daily refresh downloads it again."
                )
            if rows == 0:
                raise ValueError("no instrument in the file matched Angel One's master")
            result.changes = normalise.changes(con, "symbols", prev_file)
            result.parquet_bytes = normalise.write_symbols(con, out)
            result.ok, result.rows = not missing, rows
            if missing:
                result.error = f"{SOURCE_NAMES[source]}'s file has no {', '.join(missing)} contracts." + (
                    f" Using the file from {_day_name(previous)} for those." if carried else ""
                )
        except EmptyList as exc:
            log.warning("%s instrument file is empty", source)
            result.error = f"{SOURCE_NAMES[source]}'s file couldn't be read: {_short(exc)}"
        except Exception as exc:
            log.exception("%s instrument file could not be read", source)
            result.error = f"{SOURCE_NAMES[source]}'s file couldn't be read: {_short(exc)}"
    if not result.ok and not out.is_file() and prev_file is not None and prev_file.is_file():
        normalise.carry_forward(con, prev_file)
        normalise.write_symbols(con, out)
        result.error = f"{result.error} Using the file from {_day_name(previous)} for contracts that still exist."
    _timed(result, started)


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text[:200] or type(exc).__name__


class AlreadyRunning(Exception):
    pass


async def account_brokers(db: AsyncSession | None = None) -> list[str]:
    if db is None:
        async with ReadSessionLocal() as own:
            return await account_brokers(own)
    brokers = set(await queries.account_broker_names(db))
    return [source for source in SOURCES if source in brokers]


def sources_for(brokers: list[str], *, only: str | None = None, folder_ready: bool = False) -> list[str]:
    if only is not None:
        if only == DELTA:
            return [DELTA]
        if only == PRIMARY or not folder_ready:
            return [PRIMARY] if only == PRIMARY else [PRIMARY, only]
        return [only]
    return [PRIMARY, *(b for b in brokers if b != PRIMARY)]


Publish = Callable[[str, dict], Awaitable[None]]
Headers = Callable[[list[str]], Awaitable[dict[str, dict[str, str] | Access]]]


class Refresher:
    def __init__(
        self,
        data_dir: Path,
        urls: dict[str, str],
        keep_days: int,
        publish: Publish | None = None,
        headers: Headers | None = None,
    ):
        self.data_dir = data_dir
        self.urls = urls
        self.keep_days = keep_days
        self.publish = publish
        self.headers = headers
        self.started_at: datetime | None = None
        self.sources: list[str] = []
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return not self._idle.is_set()

    async def wait_idle(self) -> None:
        await self._idle.wait()

    async def plan(self, only: str | None = None, db: AsyncSession | None = None) -> list[str]:
        day = today_ist()
        ready = (instruments_root(self.data_dir) / day.isoformat() / INSTRUMENTS_FILE).is_file()
        return sources_for(await account_brokers(db), only=only, folder_ready=ready)

    def start(self, sources: list[str]) -> asyncio.Task:
        if self.running:
            raise AlreadyRunning
        self._idle.clear()
        self.started_at, self.sources = utcnow(), list(sources)
        self._task = asyncio.create_task(self._run(list(sources)), name="instrument-refresh")
        return self._task

    async def _run(self, sources: list[str]) -> dict[str, SourceResult]:
        day = today_ist()
        started = utcnow()
        log.info("Instrument refresh for %s: %s", day, ", ".join(sources))
        headers: dict[str, dict[str, str]] = {}
        routes: dict[str, Route] = {}
        if self.headers is not None and any(s in NEEDS_LOGIN for s in sources):
            try:
                for source, access in (await self.headers(sources)).items():
                    if isinstance(access, Access):
                        headers[source] = access.headers
                        if access.route is not None:
                            routes[source] = access.route
                    else:
                        headers[source] = access
            except Exception:
                log.exception("Couldn't read the broker sessions for the instrument download")
        try:
            overrides = await load_overrides()
            results = await asyncio.to_thread(
                build_day, self.data_dir, day, sources, self.urls, self.keep_days, headers, overrides, routes
            )
        except Exception as exc:
            log.exception("Instrument refresh failed")
            results = {s: SourceResult(s, error=f"The refresh failed: {_short(exc)}") for s in sources}
        try:
            await save_status(results, day, started)
            ok = [s for s, r in results.items() if r.ok]
            for source, result in results.items():
                log.info(
                    "%s: %s rows=%s raw=%s parquet=%s %sms %s",
                    source,
                    "ok" if result.ok else "failed",
                    result.rows,
                    result.raw_bytes,
                    result.parquet_bytes,
                    result.duration_ms,
                    result.error or "",
                )
            if ok and self.publish is not None:
                await self.publish(INSTRUMENTS_UPDATED, {"date": day.isoformat(), "sources": ok})
            if ok:
                self._warm_catalog()
        finally:
            self._idle.set()
        return results

    def warm(self) -> None:
        self._warm_catalog()

    def _warm_catalog(self) -> None:
        from .instrument_discovery import catalogs

        if catalogs.data_dir.resolve() != Path(self.data_dir).resolve():
            return
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, catalogs.warm)


async def refresh_after_login(runner: Refresher | None, db: AsyncSession, broker: str) -> bool:
    if runner is None or (broker not in NEEDS_LOGIN and broker != DELTA) or runner.running:
        return False
    now = utcnow()
    published = PUBLISHED_AT.get(broker)
    if published is not None and now.astimezone(IST).time() < published:
        return False
    try:
        async with read_session(db) as reader:
            row = await queries.instrument_source(reader, broker)
            if row is not None and row.files_date == today_ist(now) and row.last_success_at is not None:
                return False
            sources = await runner.plan(only=broker, db=reader)
        runner.start(sources)
    except AlreadyRunning:
        return False
    except Exception:
        log.exception("Couldn't start the %s instrument download after login", broker)
        return False
    return True


async def save_status(results: dict[str, SourceResult], day: date, attempted_at: datetime) -> None:
    async with SessionLocal() as db:
        for source, result in results.items():
            row = await queries.instrument_source(db, source)
            if row is None:
                row = InstrumentSource(source=source)
                queries.add_instrument_source(db, row)
            row.last_attempt_at = attempted_at
            row.duration_ms = result.duration_ms
            if result.ok:
                row.files_date = day
                row.last_success_at = utcnow()
                row.row_count = result.rows
                row.source_rows = result.source_rows
                row.raw_bytes = result.raw_bytes
                row.gzip_bytes = result.gzip_bytes
                row.parquet_bytes = result.parquet_bytes
                row.mismatch_count = result.mismatches
                changes = result.changes
                row.new_count = changes.new if changes else None
                row.expired_count = changes.expired if changes else None
                row.renamed_count = changes.renamed if changes else None
                row.last_error = None
                row.last_error_at = None
            else:
                row.last_error = result.error or "The refresh failed."
                row.last_error_at = utcnow()
        await post_refresh_updates(db, results, day)
        await db.commit()


async def post_refresh_updates(db: AsyncSession, results: dict[str, SourceResult], day: date) -> None:
    primary = results.get(PRIMARY)
    if primary is not None and not primary.ok:
        await post_update(
            db,
            level="error",
            category="instruments",
            title="Angel One instrument master failed",
            message=f"{primary.error or 'The download failed.'} The previous day's lists stay in use.",
            dedupe_key=f"instruments:{PRIMARY}:failed",
            cooldown=3 * 3600,
        )
    for source, result in results.items():
        if source == PRIMARY or result.ok:
            continue
        await post_update(
            db,
            level="warning",
            category="instruments",
            title=f"{SOURCE_NAMES[source]} instrument list failed",
            message=result.error or "The download failed; the previous file is kept.",
            dedupe_key=f"instruments:{source}:failed",
            cooldown=3 * 3600,
        )
    done = [source for source, result in results.items() if result.ok]
    if done and (primary is None or primary.ok):
        parts = [
            f"{SOURCE_NAMES[source]} {results[source].rows:,}"
            if results[source].rows
            else SOURCE_NAMES[source]
            for source in done
        ]
        failed = len(results) - len(done)
        await post_update(
            db,
            level="info",
            category="instruments",
            title=f"Instrument lists updated for {day.strftime('%d %b')}",
            message="Rows: " + ", ".join(parts) + (f". {failed} list(s) failed." if failed else "."),
        )
