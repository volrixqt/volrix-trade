from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from brokers.network.route import Route
from brokers.shared.base import (
    BrokerError,
    BrokerUnreachable,
    RateLimited,
    RouteError,
    Session,
    SessionExpired,
)
from brokers.shared.history import (
    HISTORY,
    PUBLIC_HISTORY,
    HistoryItem,
    NoHistoryAccess,
    OutOfRange,
    Row,
    chunk_days,
    sustained_rate,
)
from core.marketdata.history import DAILY, FUTURE, OPTION, HistoryPlan, WorkItem
from core.scheduling.market_calendar import IST, Calendar

from ..config.download import (
    DAILY_FLUSH_ITEMS,
    DISABLE_AFTER,
    FLUSH_ITEMS,
    FLUSH_ROWS,
    FLUSH_SECONDS,
    INGEST_BACKOFF,
    INGEST_BACKOFF_MAX,
    INGEST_TRIES,
    LOGIN_RECHECK,
    MAX_CURRENT,
    MAX_ERRORS,
    MAX_WORKERS,
    RATE_BACKOFF,
    RATE_BACKOFF_MAX,
    RATE_TRIES,
    REQUEST_SECONDS,
    SHORT_CHUNK,
    TRANSPORT_BACKOFF,
    TRANSPORT_TRIES,
    WORKERS,
)
from ..database.spool import write_daily, write_rows
from .cleaning import clean, clean_daily
from .clients import default_client, default_pacer
from .records import (
    DONE,
    FAILED,
    STOPPED,
    Access,
    AccessUnavailable,
    Account,
    Chunk,
    Grant,
    Ingest,
    ItemFailed,
    Result,
    Stopped,
    Turn,
    iso,
)

log = logging.getLogger("volrix.history")


def auto_workers(accounts: list[Account]) -> int:
    wanted = sum(max(1, math.ceil(sustained_rate(a.broker) * REQUEST_SECONDS)) for a in accounts)
    return max(WORKERS, min(wanted + 1, MAX_WORKERS))


class Downloader:
    def __init__(
        self,
        plan: HistoryPlan,
        *,
        access: Access,
        ingest: Ingest,
        calendar: Calendar,
        spool: Path | str,
        workers: int | None = None,
        clients: Callable[[str, Route | None], Any] = default_client,
        pacers: Callable[[str, int], Any] = default_pacer,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        today: date | None = None,
        flush_rows: int = FLUSH_ROWS,
        flush_items: int = FLUSH_ITEMS,
        flush_seconds: float = FLUSH_SECONDS,
        daily_ingest: Ingest | None = None,
        daily_flush_items: int = DAILY_FLUSH_ITEMS,
    ) -> None:
        self.plan = plan
        self.access = access
        self.ingest_call = ingest
        self.calendar = calendar
        self.spool = Path(spool)
        self.clients = clients
        self.sleep = sleep
        self.today = today
        self.flush_rows = flush_rows
        self.flush_items = flush_items
        self.flush_seconds = flush_seconds
        self.pacers = pacers
        self.accounts = [
            Account(a.id, a.broker, a.label, pacers(a.broker, a.id))
            for a in plan.accounts
            if a.broker in HISTORY
        ]
        self.skipped_accounts = [a for a in plan.accounts if a.broker not in HISTORY]
        self.workers = max(1, workers) if workers else auto_workers(self.working())
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.state = "downloading"
        self.message: str | None = None
        self.done = 0
        self.failed = 0
        self.rows = 0
        self.errors: list[dict[str, Any]] = []
        self.current: dict[str, str] = {}
        self.chunk: Chunk | None = None
        self.chunks = 0
        self.chunk_lock = asyncio.Lock()
        self.ingest_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()
        self.next_item = 0
        self.left: dict[str, int] = {}
        for item in plan.items:
            self.left[item.key] = self.left.get(item.key, 0) + 1
        self.daily_ingest = daily_ingest
        self.daily_flush_items = daily_flush_items
        self.queue = [*(plan.daily if daily_ingest is not None else []), *plan.items]
        self.daily_done = 0
        self.daily_failed = 0
        self.daily_rows = 0
        self.daily_errors: list[dict[str, Any]] = []
        self.daily_chunk: Chunk | None = None
        self.daily_chunks = 0
        self.daily_lock = asyncio.Lock()

    @property
    def stopping(self) -> bool:
        return self.stop_event.is_set()

    def stop(self, message: str | None = None) -> None:
        if message and self.message is None:
            self.message = message
        self.stop_event.set()

    async def pause(self, seconds: float) -> None:
        if self.sleep is not None:
            await self.sleep(seconds)
            return
        try:
            await asyncio.wait_for(self.stop_event.wait(), seconds)
        except TimeoutError:
            pass

    def day(self) -> date:
        return self.today or datetime.now(IST).date()

    async def prepare(self) -> None:
        for account in self.accounts:
            await self.prepare_account(account)

    async def prepare_account(self, account: Account) -> None:
        if account.broker in PUBLIC_HISTORY:
            account.grant = Grant(account.broker, {}, Session(access_token="", expires_at=datetime.now(UTC)))
            self.connect(account)
            return
        try:
            account.grant = await self.access(account.id, False)
        except AccessUnavailable as exc:
            account.disabled = str(exc) or "Not logged in."
            account.signed_out = True
            return
        self.connect(account)

    async def recheck_logins(self) -> None:
        for account in self.accounts:
            if not account.signed_out or self.stopping:
                continue
            try:
                grant = await self.access(account.id, False)
            except AccessUnavailable:
                continue
            except Exception:
                log.exception("Couldn't check whether %s logged in", account.label)
                continue
            async with account.lock:
                if account.http is not None:
                    account.retired.append(account.http)
                account.grant = grant
                account.refreshed = False
                account.failures = 0
                account.generation += 1
                self.connect(account)
                account.signed_out = False
                account.disabled = None
            log.info("%s logged in; using it for history from now on", account.label)

    def connect(self, account: Account) -> None:
        account.client = self.clients(account.broker, account.grant.route if account.grant else None)
        account.http = account.client.history_http()

    async def close(self) -> None:
        for account in self.accounts:
            for http in [*account.retired, account.http]:
                if http is None:
                    continue
                try:
                    await http.aclose()
                except Exception:
                    pass
            account.retired.clear()
            account.http = None

    async def run(self) -> dict[str, Any]:
        self.started_at = datetime.now(UTC)
        try:
            await self.prepare()
            usable = [a for a in self.accounts if a.disabled is None]
            log.info(
                "Downloading with %d worker(s) over %s",
                self.workers,
                ", ".join(f"{a.label} ({a.broker}, {sustained_rate(a.broker):.2f}/s)" for a in usable) or "no account",
            )
            ticker = asyncio.create_task(self.tick(), name="history flush")
            try:
                await asyncio.gather(*(self.work() for _ in range(self.workers)))
            finally:
                ticker.cancel()
            await self.flush()
            await self.flush_daily()
        finally:
            await self.close()
            self.finished_at = datetime.now(UTC)
        if self.state != FAILED:
            self.state = STOPPED if self.stopping else DONE
        if self.state == DONE and self.message is None and self.failed and not self.done and self.errors:
            self.message = self.errors[0]["message"]
        return self.summary()

    async def tick(self) -> None:
        checked = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            if time.monotonic() - checked >= LOGIN_RECHECK:
                checked = time.monotonic()
                await self.recheck_logins()
            chunk = self.chunk
            if chunk is not None and time.monotonic() - chunk.opened >= self.flush_seconds:
                await self.flush(chunk)

    async def work(self) -> None:
        while not self.stopping and self.next_item < len(self.queue):
            item = self.queue[self.next_item]
            self.next_item += 1
            label = f"{item.kind}:{item.key}"
            self.current[label] = f"{item.symbol} (daily)" if item.kind == DAILY else item.symbol
            try:
                result = await self.fetch(item)
            except Stopped:
                return
            except ItemFailed as exc:
                self.fail(item, str(exc))
                continue
            except Exception as exc:
                log.exception("Downloading %s failed", item.key)
                self.fail(item, f"Unexpected error ({type(exc).__name__}).")
                continue
            finally:
                self.current.pop(label, None)
            if item.kind == DAILY:
                if result.fetched:
                    await self.add_daily(result)
            else:
                await self.add(result)

    def settled(self, key: str) -> None:
        if self.left.get(key):
            self.left[key] -= 1

    def outstanding(self) -> list[str]:
        return [key for key, count in self.left.items() if count > 0]

    def fail(self, item: WorkItem, message: str) -> None:
        if item.kind == DAILY:
            self.daily_failed += 1
            log.warning("Daily candles of %s weren't downloaded: %s", item.symbol, message)
            if len(self.daily_errors) < MAX_ERRORS:
                self.daily_errors.append({"key": item.key, "symbol": item.symbol, "message": message})
            return
        self.settled(item.key)
        self.failed += 1
        if len(self.errors) < MAX_ERRORS:
            self.errors.append({"key": item.key, "symbol": item.symbol, "message": message})

    def daily_broker(self, account: Account, item: WorkItem) -> bool:
        return account.broker in item.tokens and (item.kind != DAILY or bool(HISTORY[account.broker].daily_days))

    def working(self) -> list[Account]:
        if self.plan.split:
            return self.accounts
        leads = {
            next((a.id for a in self.accounts if self.daily_broker(a, item)), None)
            for item in [*self.plan.items, *self.plan.daily]
        }
        return [a for a in self.accounts if a.id in leads]

    def wants_oi(self, item: WorkItem) -> bool:
        return self.plan.open_interest and item.kind in (FUTURE, OPTION)

    def cost(self, account: Account, item: WorkItem) -> int:
        limits = HISTORY[account.broker]
        days = chunk_days(account.broker, item.kind == DAILY)
        spans = math.ceil(((item.end - item.start).days + 1) / max(days, 1))
        return max(spans, 1) * (2 if limits.oi_request and self.wants_oi(item) else 1)

    def reaches(self, account: Account, start: date, daily: bool = False) -> bool:
        depth = None if daily else HISTORY[account.broker].depth_days
        if depth is not None and start < self.day() - timedelta(days=depth):
            return False
        earliest = account.earliest_of(daily)
        return earliest is None or start >= earliest

    def lightest(self, item: WorkItem, ready: list[Account]) -> Account:
        if self.wants_oi(item):
            ready = [a for a in ready if HISTORY[a.broker].oi] or ready
        ready = [a for a in ready if self.reaches(a, item.start, item.kind == DAILY)] or ready
        return min(ready, key=lambda a: (a.queued + self.cost(a, item)) / sustained_rate(a.broker))

    def pick(
        self, item: WorkItem, day: date, skip: set[int], last_error: str | None, held: Account | None = None
    ) -> Account | None:
        daily = item.kind == DAILY
        listed = [a for a in self.accounts if self.daily_broker(a, item)]
        if not listed:
            if daily:
                raise ItemFailed(f"No logged-in account with daily candles lists {item.symbol}.")
            raise ItemFailed(f"No logged-in account lists {item.symbol}.")
        if held is not None and held.id not in skip and held.can_serve(day, daily):
            return held
        ready = [a for a in listed if a.id not in skip and a.can_serve(day, daily)]
        if ready:
            return self.lightest(item, ready) if self.plan.split else ready[0]
        if last_error:
            raise ItemFailed(last_error)
        blocked = [
            a
            for a in listed
            if a.disabled is not None and (a.earliest_of(daily) is None or day >= a.earliest_of(daily))
        ]
        if blocked:
            raise ItemFailed(f"{blocked[0].label}: {blocked[0].disabled}")
        return None

    def broker_item(self, account: Account, item: WorkItem) -> HistoryItem:
        token = item.tokens[account.broker]
        return HistoryItem(
            key=item.key,
            segment=item.segment,
            token=token.token,
            symbol=token.symbol,
            exchange=token.exchange,
            lot_size=token.lot_size or item.lot_size,
        )

    async def fetch(self, item: WorkItem) -> Result:
        daily = item.kind == DAILY
        parts: list[tuple[list[Row], str]] = []
        skip: set[int] = set()
        last_error: str | None = None
        first_account: Account | None = None
        had_data = False
        empties = 0
        hi = item.end
        held: Account | None = None
        charge = 0
        try:
            while hi >= item.start:
                if self.stopping:
                    raise Stopped
                account = self.pick(item, hi, skip, last_error, held)
                if account is None:
                    break
                if account is not held:
                    if held is not None:
                        held.queued -= charge
                    charge = self.cost(account, item)
                    account.queued += charge
                    held = account
                first_account = first_account or account
                lo = max(item.start, hi - timedelta(days=chunk_days(account.broker, daily) - 1))
                earliest = account.earliest_of(daily)
                if earliest is not None:
                    lo = max(lo, earliest)
                try:
                    rows = await self.request(account, item, lo, hi)
                except OutOfRange as exc:
                    earliest = self.earliest_after(account, exc, lo, hi, daily)
                    account.set_earliest(earliest, daily)
                    log.info(
                        "%s serves %s from %s", account.label, "daily candles" if daily else "history", earliest
                    )
                    continue
                except NoHistoryAccess as exc:
                    self.disable(account, str(exc) or "This app has no access to historical data.")
                    continue
                except BrokerError as exc:
                    skip.add(account.id)
                    last_error = str(exc) or type(exc).__name__
                    log.info(
                        "%s couldn't serve %s (%s); trying the next account",
                        account.label,
                        item.symbol,
                        last_error,
                    )
                    continue
                span = (hi - lo).days + 1
                hi = lo - timedelta(days=1)
                if rows:
                    parts.append((rows, account.source))
                    had_data = True
                    empties = 0
                    continue
                if item.stop_on_empty and span >= SHORT_CHUNK:
                    empties += 1
                    if had_data or (item.kind in (FUTURE, OPTION, DAILY) and empties >= 2):
                        break
        finally:
            if held is not None:
                held.queued -= charge
        cleaned = clean_daily(parts) if daily else clean(self.calendar, item, parts)
        counts: dict[int, int] = {}
        by_source = {a.source: a.id for a in self.accounts}
        for row in cleaned:
            account_id = by_source[row[7]]
            counts[account_id] = counts.get(account_id, 0) + 1
        main = (
            max(counts, key=lambda a: counts[a]) if counts else (first_account.id if first_account else None)
        )
        source = next((a.source for a in self.accounts if a.id == main), "")
        sources = counts if counts else ({main: 0} if main is not None else {})
        return Result(item, cleaned, sources, source, max(item.start, hi + timedelta(days=1)))

    def earliest_after(
        self, account: Account, exc: OutOfRange, lo: date, hi: date, daily: bool = False
    ) -> date:
        depth = None if daily else HISTORY[account.broker].depth_days
        candidate = exc.earliest or (self.day() - timedelta(days=depth) if depth else None)
        if candidate is None or candidate <= lo:
            candidate = hi + timedelta(days=1)
        known = account.earliest_of(daily)
        return max(candidate, known) if known else candidate

    def disable(self, account: Account, reason: str) -> None:
        if account.disabled is None:
            account.disabled = reason
            log.warning("Not using %s for history in this run: %s", account.label, reason)

    def options(self, item: WorkItem) -> dict[str, Any]:
        return {"daily": True} if item.kind == DAILY else {}

    async def request(self, account: Account, item: WorkItem, lo: date, hi: date) -> list[Row]:
        broker_item = self.broker_item(account, item)
        oi = self.wants_oi(item)
        rate_tries = 0
        transport_tries = 0
        while True:
            if self.stopping:
                raise Stopped
            if account.disabled is not None:
                raise BrokerError(f"{account.label}: {account.disabled}")
            grant = account.grant
            generation = account.generation
            turn = Turn(account)
            try:
                rows = await account.client.candles(
                    grant.credentials,
                    grant.session,
                    broker_item,
                    lo,
                    hi,
                    oi=oi,
                    pacer=turn,
                    http=account.http,
                    **self.options(item),
                )
            except RateLimited as exc:
                rate_tries += 1
                if rate_tries > RATE_TRIES:
                    raise BrokerError(str(exc) or "The broker kept refusing requests (rate limit).") from None
                async with account.gate:
                    if account.pauses == turn.pauses:
                        account.limited += 1
                        await self.pause(min(RATE_BACKOFF * 2 ** (account.limited - 1), RATE_BACKOFF_MAX))
                        account.pauses += 1
                continue
            except SessionExpired:
                await self.renew(account, generation)
                continue
            except (NoHistoryAccess, OutOfRange):
                raise
            except (BrokerUnreachable, httpx.HTTPError) as exc:
                transport_tries += 1
                message = str(exc) if isinstance(exc, BrokerError) else f"Couldn't reach {account.broker}."
                if transport_tries < TRANSPORT_TRIES:
                    await self.pause(TRANSPORT_BACKOFF * transport_tries)
                    continue
                self.count_failure(account, message)
                raise BrokerUnreachable(message) from None
            except BrokerError as exc:
                if isinstance(exc, RouteError) and not exc.transient:
                    self.disable(account, str(exc))
                    raise
                if exc.status == 503:
                    transport_tries += 1
                    if transport_tries < TRANSPORT_TRIES:
                        await self.pause(TRANSPORT_BACKOFF * transport_tries)
                        continue
                    self.count_failure(account, str(exc))
                raise
            account.failures = 0
            account.limited = 0
            return rows

    def count_failure(self, account: Account, message: str) -> None:
        account.failures += 1
        if account.failures >= DISABLE_AFTER:
            self.disable(account, f"Unreachable {account.failures} times in a row ({message})")

    async def renew(self, account: Account, generation: int) -> None:
        async with account.lock:
            if account.generation != generation:
                return
            if account.refreshed:
                self.disable(account, "Not logged in.")
                account.signed_out = True
                return
            account.refreshed = True
            route = account.grant.route if account.grant else None
            try:
                account.grant = await self.access(account.id, True)
            except AccessUnavailable as exc:
                self.disable(account, str(exc) or "Not logged in.")
                account.signed_out = True
                return
            if account.grant.route != route:
                account.retired.append(account.http)
                self.connect(account)
            account.generation += 1

    async def add(self, result: Result) -> None:
        full = None
        async with self.chunk_lock:
            if self.chunk is None:
                self.chunks += 1
                name = f"chunk-{self.plan.id}-{self.chunks}.csv"
                self.chunk = Chunk(name, self.spool / name, opened=time.monotonic())
                header = True
            else:
                header = False
            chunk = self.chunk
            await asyncio.to_thread(write_rows, chunk.path, result.item.key, result.rows, header)
            chunk.results.append(result)
            chunk.rows += len(result.rows)
            if chunk.rows >= self.flush_rows or len(chunk.results) >= self.flush_items:
                full = chunk
        if full is not None:
            await self.flush(full)

    async def flush(self, only: Chunk | None = None) -> None:
        async with self.chunk_lock:
            chunk = self.chunk
            if chunk is None or (only is not None and chunk is not only):
                return
            self.chunk = None
        async with self.ingest_lock:
            await self.send(chunk)

    async def send(self, chunk: Chunk) -> None:
        if self.state == FAILED:
            chunk.path.unlink(missing_ok=True)
            return
        items = [
            [r.item.key, r.first.isoformat(), r.item.end.isoformat(), len(r.rows), r.source]
            for r in chunk.results
            if r.fetched
        ]
        if not items:
            chunk.path.unlink(missing_ok=True)
            self.accept(chunk)
            return
        error = "no answer"
        for attempt in range(INGEST_TRIES):
            try:
                reply = await self.ingest_call(chunk.name, items)
            except Exception as exc:
                reply = {"ok": False, "error": f"no answer ({type(exc).__name__})"}
            if reply.get("ok"):
                chunk.path.unlink(missing_ok=True)
                self.accept(chunk)
                return
            error = str(reply.get("error") or "unknown error")
            log.warning("Storing %s failed (attempt %d): %s", chunk.name, attempt + 1, error)
            if attempt + 1 < INGEST_TRIES:
                delay = min(INGEST_BACKOFF * 2**attempt, INGEST_BACKOFF_MAX)
                if self.sleep is not None:
                    await self.sleep(delay)
                else:
                    await asyncio.sleep(delay)
        chunk.path.unlink(missing_ok=True)
        self.state = FAILED
        self.stop(f"The history store couldn't keep the downloaded candles: {error}")

    async def add_daily(self, result: Result) -> None:
        full = None
        async with self.chunk_lock:
            if self.daily_chunk is None:
                self.daily_chunks += 1
                name = f"daily-{self.plan.id}-{self.daily_chunks}.csv"
                self.daily_chunk = Chunk(name, self.spool / name, opened=time.monotonic())
                header = True
            else:
                header = False
            chunk = self.daily_chunk
            await asyncio.to_thread(write_daily, chunk.path, result.item.key, result.rows, header)
            chunk.results.append(result)
            chunk.rows += len(result.rows)
            if len(chunk.results) >= self.daily_flush_items:
                full = chunk
                self.daily_chunk = None
        if full is not None:
            await self.send_daily(full)

    async def flush_daily(self) -> None:
        async with self.chunk_lock:
            chunk, self.daily_chunk = self.daily_chunk, None
        if chunk is not None:
            await self.send_daily(chunk)

    async def send_daily(self, chunk: Chunk) -> None:
        items = [[r.item.key, r.item.start.isoformat(), r.item.end.isoformat(), len(r.rows)] for r in chunk.results]
        error = "no answer"
        async with self.daily_lock:
            for attempt in range(INGEST_TRIES):
                try:
                    reply = await self.daily_ingest(chunk.name, items)
                except Exception as exc:
                    reply = {"ok": False, "error": f"no answer ({type(exc).__name__})"}
                if reply.get("ok"):
                    chunk.path.unlink(missing_ok=True)
                    self.daily_done += len(chunk.results)
                    self.daily_rows += chunk.rows
                    return
                error = str(reply.get("error") or "unknown error")
                log.warning("Storing %s failed (attempt %d): %s", chunk.name, attempt + 1, error)
                if attempt + 1 < INGEST_TRIES:
                    delay = min(INGEST_BACKOFF * 2**attempt, INGEST_BACKOFF_MAX)
                    if self.sleep is not None:
                        await self.sleep(delay)
                    else:
                        await asyncio.sleep(delay)
        chunk.path.unlink(missing_ok=True)
        for result in chunk.results:
            self.fail(result.item, f"The history store couldn't keep the daily candles: {error}")

    def daily_summary(self) -> dict[str, Any]:
        items = len(self.plan.daily)
        return {
            "items": items,
            "done": self.daily_done,
            "failed": self.daily_failed,
            "skipped": max(items - self.daily_done - self.daily_failed, 0),
            "rows": self.daily_rows,
            "errors": list(self.daily_errors),
        }

    def accept(self, chunk: Chunk) -> None:
        by_id = {a.id: a for a in self.accounts}
        for result in chunk.results:
            self.settled(result.item.key)
            if not result.fetched:
                continue
            self.done += 1
            self.rows += len(result.rows)
            for account_id, count in result.sources.items():
                account = by_id.get(account_id)
                if account is not None:
                    account.rows += count
                    account.items += 1

    def account_list(self) -> list[dict[str, Any]]:
        out = [a.summary() for a in self.accounts]
        out += [
            {
                "id": a.id,
                "broker": a.broker,
                "label": a.label,
                "requests": 0,
                "rows": 0,
                "items": 0,
                "disabled": "This broker has no history download.",
            }
            for a in self.skipped_accounts
        ]
        return out

    @property
    def requests(self) -> int:
        return sum(a.pacer.calls for a in self.accounts)

    def progress(self) -> dict[str, Any]:
        return {
            "items": len(self.plan.items),
            "done": self.done,
            "failed": self.failed,
            "rows": self.rows,
            "requests": self.requests,
            "current": list(self.current.values())[:MAX_CURRENT],
            "accounts": self.account_list(),
            "daily": self.daily_summary(),
        }

    def summary(self) -> dict[str, Any]:
        items = len(self.plan.items)
        return {
            "run": self.plan.id,
            "reason": self.plan.reason,
            "state": self.state,
            "started_at": iso(self.started_at),
            "finished_at": iso(self.finished_at),
            "items": items,
            "done": self.done,
            "failed": self.failed,
            "skipped": max(items - self.done - self.failed, 0),
            "rows": self.rows,
            "requests": self.requests,
            "accounts": self.account_list(),
            "errors": list(self.errors),
            "message": self.message,
            "daily": self.daily_summary(),
        }
