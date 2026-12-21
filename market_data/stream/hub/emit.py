from __future__ import annotations

import logging
import struct
from datetime import date
from functools import partial
from typing import Any

from core.marketdata.codec import (
    CANDLE,
    HEADER,
    KIND_CANDLES,
    MAX_BATCH,
    TICK,
    VERSION,
    pack_candle,
    pack_tick,
)
from core.marketdata.ticks import (
    SEGMENT_EXCHANGE,
    SEGMENT_NAMES,
    Candle,
    Tick,
)
from core.messaging.messaging import MD_BAR, MD_TICK

from ..candles.builder import Result
from ..candles.clock import ist_date, trading_day
from ..database.tickfile import batch_record, event_record

log = logging.getLogger("volrix.stream.hub")

BAD_TICK_LOGS = 20
ONE_CANDLE = HEADER.pack(VERSION, KIND_CANDLES, 1)
CODE_EXCHANGE = {code: SEGMENT_EXCHANGE[name] for code, name in SEGMENT_NAMES.items()}


def _chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _candles(records: list[bytes]) -> bytes:
    return HEADER.pack(VERSION, KIND_CANDLES, len(records)) + b"".join(records)


class EmitMixin:
    def _day(self, now_ms: int) -> date:
        day = trading_day(now_ms)
        if self.today[0] != day:
            self.today = (day, ist_date(now_ms))
        return self.today[1]

    def _event(self, name: str, now_ms: int, **data: Any) -> None:
        if self.archive.file is not None:
            self.archive.put((self._day(now_ms), event_record(name, now_ms, **data)))

    def _segment_subject(self, template: str, code: int) -> str:
        found = self.subjects.get((template, code))
        if found is None:
            found = self.subjects[(template, code)] = template.format(segment=SEGMENT_NAMES[code])
        return found

    def _pack_ticks(self, name: str, ticks: list[Tick]) -> tuple[list[Tick], list[bytes]]:
        try:
            return ticks, [pack_tick(t) for t in ticks]
        except (struct.error, KeyError, ValueError, TypeError):
            pass
        kept: list[Tick] = []
        records: list[bytes] = []
        for tick in ticks:
            try:
                record = pack_tick(tick)
            except (struct.error, KeyError, ValueError, TypeError) as exc:
                self.counters.bad_ticks += 1
                if self.counters.bad_ticks <= BAD_TICK_LOGS:
                    log.warning("Dropped a tick of %s from %s that can't be packed (%s)", tick.key, name, exc)
                continue
            kept.append(tick)
            records.append(record)
        return kept, records

    def _emit_ticks(
        self, name: str, account: int, epoch: int, records: list[bytes], now_ms: int, ticks: list[Tick]
    ) -> None:
        groups: dict[int, list[bytes]] = {}
        for record in records:
            found = groups.get(record[2])
            if found is None:
                groups[record[2]] = [record]
            else:
                found.append(record)
        distributor = self.distributor
        size = distributor.per_message(TICK.size)
        for code, items in groups.items():
            subject = self._segment_subject(MD_TICK, code)
            for chunk in _chunks(items, size):
                distributor.ticks(subject, b"".join(chunk), len(chunk), TICK.size)
        if self.watched:
            self._emit_watched(groups, size)
        if self.archive.file is not None:
            day = self._day(now_ms)
            for start in range(0, len(records), MAX_BATCH):
                chunk = records[start : start + MAX_BATCH]
                self.archive.put(
                    (day, batch_record(name, account, epoch, now_ms, chunk, ticks[start : start + MAX_BATCH]))
                )

    def _emit(self, result: Result) -> None:
        if result.closed:
            self._bars(result.closed, True)
        if result.amended:
            self._bars(list(result.amended.values()), False)
        for exchange, minute, candles, expected in result.exchange_minutes:
            mark = None
            if minute > self.watermark:
                self.watermark = mark = minute
            complete = None
            if self.redis.redis is not None:
                item = self.minute_events.add(exchange, minute, expected, len(candles))
                self.redis.mark(mark, partial(self.minute_events.bars_done, item))
                complete = partial(self.minute_events.greeks_done, item)
            records = self._minute_records(exchange, minute, candles)
            if self.greeks is not None:
                self.greeks.minute(exchange, minute, records, expected, complete)
            elif complete is not None:
                complete(0, False)
            for queue in self.exchange_listeners:
                queue.put_nowait((exchange, minute, candles))

    def note_minute(self, exchange: str, minute: int, name: str, received: float) -> None:
        if self.greeks is not None:
            self.greeks.note(exchange, minute, name, received)

    def _bars(self, candles: list[Candle], fresh: bool) -> None:
        records = self.records
        groups: dict[int, list[bytes]] = {}
        bars = []
        for candle in candles:
            record = pack_candle(candle)
            code = record[1]
            slot = (CODE_EXCHANGE[code], candle.minute)
            if fresh:
                waiting = records.get(slot)
                if waiting is None:
                    records[slot] = [record]
                else:
                    waiting.append(record)
            elif slot in records:
                self.revised.add(slot)
            bars.append((candle, ONE_CANDLE + record))
            found = groups.get(code)
            if found is None:
                groups[code] = [record]
            else:
                found.append(record)
        self.redis.bars(bars)
        distributor = self.distributor
        size = distributor.per_message(CANDLE.size)
        for code, items in groups.items():
            subject = self._segment_subject(MD_BAR, code)
            for chunk in _chunks(items, size):
                distributor.publish(subject, _candles(chunk))

    def _minute_records(self, exchange: str, minute: int, candles: list[Candle]) -> list[bytes]:
        slot = (exchange, minute)
        records = self.records.pop(slot, None)
        if slot in self.revised or records is None or len(records) != len(candles):
            self.revised.discard(slot)
            records = [pack_candle(c) for c in candles]
        return records
