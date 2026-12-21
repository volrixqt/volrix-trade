from __future__ import annotations

from collections.abc import Iterable

from core.marketdata.codec import TICK
from core.marketdata.ticks import SEGMENT_CODES, split_key
from core.messaging.messaging import MD_WATCH

from ..config.hub import MAX_WATCHED, WATCH_TTL

TOKEN = slice(6, 10)


def _token(key: str) -> tuple[int, bytes] | None:
    try:
        segment, token = split_key(key)
        return SEGMENT_CODES[segment], token.to_bytes(4, "little")
    except (ValueError, KeyError, OverflowError):
        return None


class WatchMixin:
    def watch_keys(self, owner: str, keys: Iterable[str]) -> int:
        found = frozenset(t for t in map(_token, list(keys)[:MAX_WATCHED]) if t is not None)
        now = self.mono()
        if found:
            self.watches[owner] = (now + WATCH_TTL, found)
        else:
            self.watches.pop(owner, None)
        self._rewatch(now)
        return len(found)

    def _rewatch(self, now: float) -> None:
        self.watches = {owner: held for owner, held in self.watches.items() if held[0] > now}
        watched: dict[int, set[bytes]] = {}
        for _, found in self.watches.values():
            for code, token in found:
                watched.setdefault(code, set()).add(token)
        self.watched = {code: frozenset(tokens) for code, tokens in watched.items()}
        self.watch_until = min((held[0] for held in self.watches.values()), default=0.0)

    def _emit_watched(self, groups: dict[int, list[bytes]], size: int) -> None:
        now = self.mono()
        if now >= self.watch_until:
            self._rewatch(now)
        watched = self.watched
        records = [
            record
            for code, items in groups.items()
            if (tokens := watched.get(code))
            for record in items
            if record[TOKEN] in tokens
        ]
        if not records:
            return
        self.counters.watched += len(records)
        distributor = self.distributor
        for start in range(0, len(records), size):
            chunk = records[start : start + size]
            distributor.ticks(MD_WATCH, b"".join(chunk), len(chunk), TICK.size)

    def watch_status(self) -> dict[str, int]:
        return {"owners": len(self.watches), "instruments": sum(len(t) for t in self.watched.values())}
