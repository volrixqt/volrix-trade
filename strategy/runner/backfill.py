from __future__ import annotations

from datetime import datetime
from typing import Any

from core.marketdata.store import expires_at, first_key, left_key, parse_pending, pending_key
from strategy.runner.times import MINUTE_MS, naive_ist

BACKFILL_PATIENCE_MS = 20 * MINUTE_MS
FAILED_SUFFIX = ":failed"
NAMED_FAILURES = 10


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'s' if count != 1 else ''}"


class BackfillMixin:
    backfill_lost: frozenset[str] = frozenset()
    backfill_lost_fields: frozenset[str] = frozenset()
    backfill_unread: frozenset[str] = frozenset()
    backfill_since: datetime | None = None

    def backfill_entries(self, prefetched: dict[str, Any] | None = None) -> dict[str, dict]:
        if self.redis is None or self.day is None:
            return {}
        try:
            raw = prefetched["pending"] if prefetched is not None else self.redis.hgetall(pending_key(self.day))
            return parse_pending(raw)
        except Exception:
            return {}

    def backfill_left(self, field: str, reads: list[str]) -> set[str] | None:
        try:
            flags = self.redis.smismember(left_key(self.day, field), reads)
        except Exception:
            return None
        return {key for key, flag in zip(reads, flags or (), strict=False) if int(flag or 0)}

    def backfill_failed(self, fields: set[str]) -> tuple[set[str], set[str]]:
        reads = sorted(self.read_keys()) if fields else []
        failed: set[str] = set()
        unread: set[str] = set()
        for field in sorted(fields) if reads else ():
            try:
                flags = self.redis.smismember(left_key(self.day, field) + FAILED_SUFFIX, reads)
            except Exception:
                unread.add(field)
                continue
            failed |= {key for key, flag in zip(reads, flags or (), strict=False) if int(flag or 0)}
        return failed, unread

    def note_backfill_failures(self, finished: set[str]) -> None:
        fields = finished | self.backfill_unread
        if not fields:
            return
        failed, unread = self.backfill_failed(fields)
        self.backfill_unread = frozenset(unread)
        if failed:
            self.backfill_lost |= failed
            self.backfill_lost_fields |= fields - unread

    def report_backfill(self, candle: datetime) -> None:
        if self.backfill_unread:
            return
        since, self.backfill_since = self.backfill_since, None
        if self.backfill_lost:
            text = self.backfill_failure_text(
                set(self.backfill_lost), set(self.backfill_lost_fields), since or candle
            )
            self.backfill_lost = self.backfill_lost_fields = frozenset()
            self.events.log(text, "warning")
        elif since is not None:
            self.events.log(f"Today's earlier candles are in; running from {since:%H:%M}.")

    def backfill_name(self, key: str) -> str:
        for handler in self.data_handlers.values():
            try:
                name = handler.symbol_for(key)
            except Exception:
                name = None
            if name:
                return str(name)
        return key

    def backfill_failure_text(self, failed: set[str], fields: set[str], candle: datetime) -> str:
        names = sorted(self.backfill_name(key) for key in failed)
        shown = ", ".join(names[:NAMED_FAILURES])
        if len(names) > NAMED_FAILURES:
            shown += f" and {len(names) - NAMED_FAILURES:,} more"
        joined = min((self.backfill_until.get(field) or 0 for field in fields), default=0)
        window = f"before {naive_ist(joined):%H:%M}" if joined else "from the session start"
        return (
            f"Today's earlier candles of {plural(len(names), 'instrument')} this strategy reads failed to "
            f"download: {shown}. Their minutes {window} are missing, so indicators and prices that need them "
            f"may be off; running from {candle:%H:%M}."
        )

    def backfill_pending(
        self, prefetched: dict[str, Any] | None = None
    ) -> tuple[dict[str, dict], set[str], int]:
        entries = self.backfill_entries(prefetched)
        reads = sorted(self.read_keys()) if entries else []
        exchanges = {self.exchange, *self.side_exchanges}
        now_ms = self.clock() * 1000
        out: dict[str, dict] = {}
        missing: set[str] = set()
        for field, entry in entries.items():
            if entry.get("until"):
                self.backfill_until[field] = int(entry["until"])
            left = self.backfill_left(field, reads) if entry.get("tracked") and reads else None
            if left is not None:
                if not left:
                    continue
                entry = {**entry, "per_key": True}
            elif exchanges & set(entry.get("exchanges") or ()):
                left = set()
            else:
                continue
            if now_ms - int(entry.get("asked") or 0) > BACKFILL_PATIENCE_MS:
                if field not in self.backfill_stale:
                    self.backfill_stale.add(field)
                    self.events.log(
                        "Today's earlier candles are still downloading after "
                        f"{BACKFILL_PATIENCE_MS // MINUTE_MS} minutes; running without waiting for them.",
                        "warning",
                    )
                continue
            out[field] = entry
            missing |= left
        if missing:
            self.announce_reads(missing)
        return out, missing, len(reads)

    def announce_reads(self, keys: set[str]) -> None:
        fresh = sorted(keys - self.backfill_announced)
        if not fresh:
            return
        name = first_key(self.day)
        try:
            self.redis.sadd(name, *fresh)
            self.redis.expire(name, max(int(expires_at(self.day) - self.clock()), 60))
        except Exception:
            return
        self.backfill_announced.update(fresh)

    def backfill_ready(self, candle: datetime, prefetched: dict[str, Any] | None = None) -> bool:
        pending, missing, reads = self.backfill_pending(prefetched)
        finished = self.backfill_seen - set(pending)
        if finished:
            forget = getattr(self.data, "forget_today", None)
            if callable(forget):
                self.guarded("Reloading today's candles", forget)
        self.note_backfill_failures(finished)
        self.backfill_seen = set(pending)
        if pending and not self.backfill_cleared:
            joined = min((int(entry.get("until") or 0) for entry in pending.values()), default=0)
            since = naive_ist(joined) if joined else candle
            whole = [entry for entry in pending.values() if not entry.get("per_key")]
            if missing:
                message = (
                    f"Waiting for today's earlier candles of {len(missing):,} of this strategy's "
                    f"{plural(reads, 'instrument')}"
                )
                detail = (
                    f"{'it' if len(missing) == 1 else 'they'} joined the stream at {since:%H:%M}, so their "
                    "minutes from the session start are being fetched from the brokers, before the "
                    "instruments no strategy reads."
                )
                if whole:
                    count = sum(int(entry.get("keys") or 0) for entry in whole)
                    detail += f" An older request for {plural(count, 'instrument')} on its exchange is pending too."
            else:
                count = sum(int(entry.get("keys") or 0) for entry in whole)
                places = sorted({name for entry in whole for name in entry.get("exchanges") or ()})
                message = f"Waiting for today's earlier candles to download ({plural(count, 'instrument')})"
                detail = (
                    f"{plural(count, 'instrument')} on {', '.join(places) or 'its exchange'} joined the stream "
                    f"at {since:%H:%M}, so their minutes from the session start are being fetched from the brokers."
                )
            if not self.backfill_waiting:
                self.backfill_waiting = True
                self.events.log(f"{message}: {detail} The strategy runs once they are in.")
            self.set_state("waiting", message)
            self.events.flush()
            return False
        if self.backfill_waiting:
            self.backfill_waiting = False
            self.backfill_since = candle
        self.report_backfill(candle)
        self.backfill_cleared = True
        return True

    def backfill_given_up(self) -> None:
        if not self.backfill_waiting:
            return
        self.backfill_waiting = False
        self.backfill_lost = self.backfill_lost_fields = self.backfill_unread = frozenset()
        self.events.log(
            "The session ended while today's earlier candles were still downloading, so the strategy "
            "didn't run for the rest of it. It starts with the next session.",
            "warning",
        )
