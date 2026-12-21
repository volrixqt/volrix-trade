from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any

from brokers.shared.history import HISTORY
from core.marketdata.history import HistoryPlan, WorkItem

from ..config.backfill import ACCOUNTS_AT_ONCE
from ..config.download import MAX_ERRORS
from ..download.download import Downloader
from ..download.records import Account, ItemFailed, Result, Stopped
from .records import (
    FETCHING,
    Complete,
    Counted,
    Entry,
    Job,
    KeyDone,
    Ready,
    Ticket,
    Window,
    Writer,
    add_up,
    exchange_of,
    moment,
    to_candle,
    widen,
)

log = logging.getLogger("volrix.history.backfill")


class BackfillDownloader(Downloader):
    def __init__(
        self,
        plan: HistoryPlan,
        *,
        write: Writer,
        ready: Ready,
        complete: Complete,
        key_done: KeyDone | None = None,
        **kwargs,
    ) -> None:
        super().__init__(plan, ingest=self._never, **kwargs)
        for account in self.accounts:
            account.pacer = Counted(account.pacer, account.id)
        self.per_account = self.workers
        self.workers = self.per_account * ACCOUNTS_AT_ONCE
        self.lined: dict[int | None, int] = {}
        self.aloft: dict[int | None, int] = {}
        self.write = write
        self.ready = ready
        self.complete = complete
        self.key_done = key_done
        self.first: frozenset[str] = frozenset()
        self.fetched = 0
        self.filled = 0
        self.replaced = 0
        self.spans: dict[str, list[int]] = {}
        self.queue: deque[Entry] = deque()
        self.queued: dict[str, Entry] = {}
        self.flying: dict[int, Entry] = {}
        self.total = 0
        self.pending = 0
        self.busy = 0
        self.closed = False
        self.changed = asyncio.Event()
        self.waiting: asyncio.Queue[Job | None] = asyncio.Queue()
        self.writer: asyncio.Task | None = None

    @staticmethod
    async def _never(_name: str, _items: list[list[Any]]) -> dict[str, Any]:
        return {"ok": False, "error": "A backfill doesn't ingest into DuckDB."}

    @property
    def accepting(self) -> bool:
        return not self.closed and not self.stopping

    def pulse(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    def stop(self, message: str | None = None) -> None:
        super().stop(message)
        self.pulse()

    def hold(self) -> None:
        self.pending += 1

    def release(self) -> None:
        self.pending -= 1
        self.pulse()

    async def merge(self, ticket: Ticket, plan: HistoryPlan, front: bool) -> None:
        await self.add_accounts(plan.accounts)
        block: list[Entry] = []
        moved: set[int] = set()
        for item in plan.items:
            raw = plan.windows.get(item.key)
            if raw is None:
                continue
            window = Window(*raw)
            entry = self.queued.get(item.key)
            if entry is None:
                entry = self.queued[item.key] = Entry(item, window, lead=self.lead(item))
                self.lined[entry.lead] = self.lined.get(entry.lead, 0) + 1
                self.total += 1
                block.append(entry)
                moved.add(id(entry))
            else:
                entry.window = entry.window.union(window)
                if front and id(entry) not in moved:
                    block.append(entry)
                    moved.add(id(entry))
            entry.owners.append((ticket, window))
            ticket.left += 1
        ticket.items = ticket.left
        ticket.state = "queued"
        if front:
            self.queue = deque([*block, *(entry for entry in self.queue if id(entry) not in moved)])
        else:
            self.queue.extend(block)
        self.reorder()
        self.pulse()

    def prefer(self, keys: set[str] | frozenset[str]) -> int:
        self.first = frozenset(keys)
        moved = self.reorder()
        if moved:
            self.pulse()
        return moved

    def reorder(self) -> int:
        if not self.first or not self.queue:
            return 0
        first = self.first
        ahead = [entry for entry in self.queue if entry.item.key in first]
        if not ahead:
            return 0
        rest = [entry for entry in self.queue if entry.item.key not in first]
        self.queue = deque([*ahead, *rest])
        return len(ahead)

    def lead(self, item: WorkItem) -> int | None:
        return next((account.id for account in self.accounts if account.broker in item.tokens), None)

    def next_entry(self) -> Entry | None:
        free = {
            lead for lead, count in self.lined.items() if count and self.aloft.get(lead, 0) < self.per_account
        }
        if not free:
            return None
        for position, entry in enumerate(self.queue):
            if entry.lead in free:
                del self.queue[position]
                self.lined[entry.lead] -= 1
                return entry
        return None

    async def add_accounts(self, planned: list[Any]) -> None:
        known = {account.id for account in self.accounts}
        for found in planned:
            if found.id in known or found.broker not in HISTORY:
                continue
            pacer = Counted(self.pacers(found.broker, found.id), found.id)
            account = Account(found.id, found.broker, found.label, pacer)
            self.accounts.append(account)
            known.add(found.id)
            await self.prepare_account(account)

    def options(self, item: WorkItem) -> dict[str, Any]:
        entry = self.flying.get(id(item))
        return {"until": moment(entry.window.until)} if entry is not None else {}

    async def run(self) -> dict[str, Any]:
        self.writer = asyncio.create_task(self.write_all(), name="backfill writes")
        try:
            return await super().run()
        finally:
            if not self.writer.done():
                self.writer.cancel()

    async def work(self) -> None:
        while not self.stopping:
            if not self.queue:
                if self.closed or (not self.pending and not self.busy):
                    self.closed = True
                    self.pulse()
                    return
                await self.changed.wait()
                continue
            entry = self.next_entry()
            if entry is None:
                await self.changed.wait()
                continue
            if self.queued.get(entry.item.key) is entry:
                del self.queued[entry.item.key]
            await self.take(entry)

    async def take(self, entry: Entry) -> None:
        item = entry.item
        self.busy += 1
        self.aloft[entry.lead] = self.aloft.get(entry.lead, 0) + 1
        self.flying[id(item)] = entry
        self.current[item.key] = item.symbol
        token = FETCHING.set(entry)
        try:
            result = await self.fetch(item)
        except Stopped:
            return
        except ItemFailed as exc:
            await self.waiting.put((entry, None, str(exc)))
            return
        except Exception as exc:
            log.exception("Downloading %s failed", item.key)
            await self.waiting.put((entry, None, f"Unexpected error ({type(exc).__name__})."))
            return
        finally:
            FETCHING.reset(token)
            self.current.pop(item.key, None)
            self.flying.pop(id(item), None)
            self.busy -= 1
            self.aloft[entry.lead] -= 1
            self.pulse()
        await self.waiting.put((entry, result, None))

    async def write_all(self) -> None:
        while (job := await self.waiting.get()) is not None:
            entry, result, error = job
            try:
                finished = (
                    self.drop(entry, error or "") if result is None else await self.store(entry, result)
                )
            except Exception as exc:
                log.exception("Couldn't store the backfill of %s", entry.item.key)
                finished = self.drop(entry, f"Unexpected error ({type(exc).__name__}).")
            if self.key_done is not None:
                try:
                    await self.key_done(entry.item.key, [ticket for ticket, _ in entry.owners], entry.failed)
                except Exception:
                    log.exception("Couldn't mark %s as backfilled", entry.item.key)
            if not finished:
                continue
            try:
                await self.complete([(ticket, self.figures(ticket)) for ticket in finished], self.drain())
            except Exception:
                log.exception("Couldn't finish a backfill request")

    def count_down(self, ticket: Ticket) -> bool:
        ticket.left -= 1
        return ticket.left == 0 and not ticket.closed

    def drop(self, entry: Entry, message: str) -> list[Ticket]:
        entry.failed = True
        self.fail(entry.item, message)
        finished = []
        for ticket, _ in entry.owners:
            ticket.failed += 1
            if len(ticket.errors) < MAX_ERRORS:
                ticket.errors.append({"key": entry.item.key, "symbol": entry.item.symbol, "message": message})
            add_up(ticket.calls, entry.calls)
            if self.count_down(ticket):
                finished.append(ticket)
        return finished

    async def store(self, entry: Entry, result: Result) -> list[Ticket]:
        key = entry.item.key
        window = entry.window
        rows = [row for row in result.rows if window.first <= row[0] < window.until]
        self.fetched += len(rows)
        await self.ready(window.until)
        candles = [to_candle(key, row, row[7]) for row in rows]
        written: dict[Window, tuple[int, int]] = {}
        try:
            for own in sorted({own for _, own in entry.owners}, key=lambda w: (w.until, w.start)):
                mine = [candle for candle in candles if candle.minute < own.until]
                written[own] = await self.write(key, mine, own.first, own.start, own.until)
        except Exception as exc:
            log.warning("Couldn't write the backfill of %s (%s)", key, type(exc).__name__)
            return self.drop(entry, f"Couldn't write to Redis ({type(exc).__name__}).")
        filled = sum(f for f, _ in written.values())
        replaced = sum(r for _, r in written.values())
        self.done += 1
        self.filled += filled
        self.replaced += replaced
        self.rows += filled + replaced
        exchange = exchange_of(key)
        if filled or replaced:
            widen(self.spans, exchange, window)
        by_id = {a.id: a for a in self.accounts}
        for account_id, count in result.sources.items():
            account = by_id.get(account_id)
            if account is not None:
                account.rows += count
                account.items += 1
        by_source = {a.source: a.id for a in self.accounts}
        finished = []
        for ticket, own in entry.owners:
            own_filled, own_replaced = written[own]
            mine = [row for row in rows if own.first <= row[0] < own.until]
            ticket.done += 1
            ticket.fetched += len(mine)
            ticket.filled += own_filled
            ticket.replaced += own_replaced
            if own_filled or own_replaced:
                widen(ticket.spans, exchange, own)
            counts: dict[int, int] = {}
            for row in mine:
                account_id = by_source.get(row[7])
                if account_id is not None:
                    counts[account_id] = counts.get(account_id, 0) + 1
            for account_id in result.sources:
                tally = ticket.sources.setdefault(account_id, [0, 0])
                tally[0] += counts.get(account_id, 0)
                tally[1] += 1
            add_up(ticket.calls, entry.calls)
            if self.count_down(ticket):
                finished.append(ticket)
        return finished

    def drain(self) -> dict[str, list[int]]:
        spans, self.spans = self.spans, {}
        return spans

    async def flush(self, only=None) -> None:
        if only is not None or self.writer is None or self.writer.done():
            return
        await self.waiting.put(None)
        await self.writer

    def figures(self, ticket: Ticket) -> dict[str, Any]:
        accounts = []
        for account in self.account_list():
            rows, items = ticket.sources.get(account["id"], (0, 0))
            accounts.append(
                {**account, "requests": ticket.calls.get(account["id"], 0), "rows": rows, "items": items}
            )
        return {
            "items": ticket.items,
            "done": ticket.done,
            "failed": ticket.failed,
            "skipped": max(ticket.items - ticket.done - ticket.failed, 0),
            "rows": ticket.filled + ticket.replaced,
            "requests": sum(ticket.calls.values()),
            "accounts": accounts,
            "errors": list(ticket.errors),
            "fetched": ticket.fetched,
            "filled": ticket.filled,
            "replaced": ticket.replaced,
            "windows": {exchange: span for exchange, span in sorted(ticket.spans.items())},
        }

    def progress(self) -> dict[str, Any]:
        return {
            **super().progress(),
            "items": self.total,
            "fetched": self.fetched,
            "filled": self.filled,
            "replaced": self.replaced,
        }

    def summary(self) -> dict[str, Any]:
        return {
            **super().summary(),
            "items": self.total,
            "skipped": max(self.total - self.done - self.failed, 0),
            "fetched": self.fetched,
            "filled": self.filled,
            "replaced": self.replaced,
            "windows": {exchange: span for exchange, span in sorted(self.spans.items())},
        }
