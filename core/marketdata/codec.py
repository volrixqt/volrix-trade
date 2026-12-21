from __future__ import annotations

import json
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from .ticks import (
    BROKER_CODES,
    BROKER_NAMES,
    SEGMENT_CODES,
    SEGMENT_NAMES,
    Candle,
    GreekRow,
    Tick,
    parse_source,
    source_name,
    split_key,
)

VERSION = 1
KIND_TICKS = 1
KIND_CANDLES = 2
KIND_GREEKS = 3

HEADER = struct.Struct("<BBH")
TICK = struct.Struct("<HBBHIqqqiIQiIiiii")
CANDLE = struct.Struct("<BBBHIqiiiiQII")
GREEK = struct.Struct("<BBIq7d")
GREEK_BATCH = 8000

TS, LTT, LTQ, VOLUME, ATP, OI, BID, ASK, BID_QTY, ASK_QTY = (1 << n for n in range(10))
OI_ONLY = 1 << 10
FINAL, CANDLE_OI, REVISED, BACKFILLED = 1, 2, 4, 8
MAX_BATCH = 65535
MINUTE_HEADER = "Md-Minute"
EXCHANGE_HEADER = "Md-Exchange"
EXCHANGES_HEADER = "Md-Exchanges"


class CodecError(ValueError):
    pass


@lru_cache(maxsize=256)
def _source(source: str) -> tuple[int, int]:
    if not source:
        return 0, 0
    broker, account = parse_source(source)
    return BROKER_CODES.get(broker, 0), account


@lru_cache(maxsize=256)
def _source_text(broker: int, account: int) -> str:
    if broker == 0 and account == 0:
        return ""
    return source_name(BROKER_NAMES.get(broker, "replay"), account)


@lru_cache(maxsize=65536)
def _key(segment: int, token: int) -> str:
    return f"{SEGMENT_NAMES[segment]}:{token}"


@lru_cache(maxsize=1 << 18)
def _segment(key: str) -> tuple[int, int]:
    segment, token = split_key(key)
    return SEGMENT_CODES[segment], token


def tick_key(segment: int, token: int) -> str:
    return _key(segment, token)


def segment_code(key: str) -> int:
    return _segment(key)[0]


def pack_tick(tick: Tick) -> bytes:
    segment, token = _segment(tick.key)
    broker, account = _source(tick.source)
    flags = OI_ONLY if tick.oi_only else 0
    if tick.ts is not None:
        flags |= TS
    if tick.ltt is not None:
        flags |= LTT
    if tick.ltq is not None:
        flags |= LTQ
    if tick.volume is not None:
        flags |= VOLUME
    if tick.atp is not None:
        flags |= ATP
    if tick.oi is not None:
        flags |= OI
    if tick.bid is not None:
        flags |= BID
    if tick.ask is not None:
        flags |= ASK
    if tick.bid_qty is not None:
        flags |= BID_QTY
    if tick.ask_qty is not None:
        flags |= ASK_QTY
    return TICK.pack(
        flags,
        segment,
        broker,
        account,
        token,
        tick.ts or 0,
        tick.ltt or 0,
        tick.recv_ts,
        tick.ltp,
        tick.ltq or 0,
        tick.volume or 0,
        tick.atp or 0,
        tick.oi or 0,
        tick.bid or 0,
        tick.ask or 0,
        tick.bid_qty or 0,
        tick.ask_qty or 0,
    )


def _unpack_tick(values: tuple) -> Tick:
    (
        flags,
        segment,
        broker,
        account,
        token,
        ts,
        ltt,
        recv_ts,
        ltp,
        ltq,
        volume,
        atp,
        oi,
        bid,
        ask,
        bq,
        aq,
    ) = values
    return Tick(
        key=_key(segment, token),
        ts=ts if flags & TS else None,
        ltt=ltt if flags & LTT else None,
        recv_ts=recv_ts,
        ltp=ltp,
        ltq=ltq if flags & LTQ else None,
        volume=volume if flags & VOLUME else None,
        atp=atp if flags & ATP else None,
        oi_only=bool(flags & OI_ONLY),
        oi=oi if flags & OI else None,
        bid=bid if flags & BID else None,
        ask=ask if flags & ASK else None,
        bid_qty=bq if flags & BID_QTY else None,
        ask_qty=aq if flags & ASK_QTY else None,
        source=_source_text(broker, account),
    )


def pack_candle(candle: Candle) -> bytes:
    segment, token = _segment(candle.key)
    broker, account = _source(candle.source)
    flags = (
        (FINAL if candle.final else 0)
        | (CANDLE_OI if candle.oi is not None else 0)
        | (REVISED if candle.revised else 0)
        | (BACKFILLED if candle.backfilled else 0)
    )
    return CANDLE.pack(
        flags,
        segment,
        broker,
        account,
        token,
        candle.minute,
        candle.open,
        candle.high,
        candle.low,
        candle.close,
        candle.volume,
        candle.oi or 0,
        candle.ticks,
    )


def _unpack_candle(values: tuple) -> Candle:
    flags, segment, broker, account, token, minute, o, h, low, c, volume, oi, ticks = values
    return Candle(
        key=_key(segment, token),
        minute=minute,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=volume,
        oi=oi if flags & CANDLE_OI else None,
        ticks=ticks,
        source=_source_text(broker, account),
        final=bool(flags & FINAL),
        revised=bool(flags & REVISED),
        backfilled=bool(flags & BACKFILLED),
    )


def _frame(kind: int, records: list[bytes]) -> bytes:
    if len(records) > MAX_BATCH:
        raise CodecError(f"At most {MAX_BATCH} records per message")
    return HEADER.pack(VERSION, kind, len(records)) + b"".join(records)


def encode_ticks(ticks: Iterable[Tick]) -> bytes:
    return _frame(KIND_TICKS, [pack_tick(t) for t in ticks])


def encode_tick(tick: Tick) -> bytes:
    return HEADER.pack(VERSION, KIND_TICKS, 1) + pack_tick(tick)


def encode_candles(candles: Iterable[Candle]) -> bytes:
    return _frame(KIND_CANDLES, [pack_candle(c) for c in candles])


def encode_candle(candle: Candle) -> bytes:
    return HEADER.pack(VERSION, KIND_CANDLES, 1) + pack_candle(candle)


def _body(data: bytes, kind: int, record: struct.Struct) -> memoryview:
    if len(data) < HEADER.size:
        raise CodecError("Message too short")
    version, found, count = HEADER.unpack_from(data)
    if version != VERSION:
        raise CodecError(f"Unknown codec version {version}")
    if found != kind:
        raise CodecError(f"Expected record kind {kind}, got {found}")
    body = memoryview(data)[HEADER.size :]
    if len(body) != count * record.size:
        raise CodecError("Message length doesn't match its record count")
    return body


def decode_ticks(data: bytes) -> list[Tick]:
    return [_unpack_tick(v) for v in TICK.iter_unpack(_body(data, KIND_TICKS, TICK))]


def decode_candles(data: bytes) -> list[Candle]:
    return [_unpack_candle(v) for v in CANDLE.iter_unpack(_body(data, KIND_CANDLES, CANDLE))]


def candle_body(data: bytes) -> memoryview:
    return _body(data, KIND_CANDLES, CANDLE)


def tick_body(data: bytes) -> memoryview:
    return _body(data, KIND_TICKS, TICK)


def pack_greek(row: GreekRow) -> bytes:
    segment, token = _segment(row.key)
    return GREEK.pack(
        (row.model & 0x0F) << 4 | (row.source & 0x0F),
        segment,
        token,
        row.minute,
        row.iv,
        row.delta,
        row.gamma,
        row.theta,
        row.vega,
        row.forward,
        row.tte,
    )


def _unpack_greek(values: tuple) -> GreekRow:
    flags, segment, token, minute, iv, delta, gamma, theta, vega, forward, tte = values
    return GreekRow(
        key=_key(segment, token),
        minute=minute,
        iv=iv,
        delta=delta,
        gamma=gamma,
        theta=theta,
        vega=vega,
        forward=forward,
        tte=tte,
        model=flags >> 4,
        source=flags & 0x0F,
    )


def encode_greeks(rows: Iterable[GreekRow]) -> bytes:
    return _frame(KIND_GREEKS, [pack_greek(row) for row in rows])


def encode_greek(row: GreekRow) -> bytes:
    return HEADER.pack(VERSION, KIND_GREEKS, 1) + pack_greek(row)


def decode_greeks(data: bytes) -> list[GreekRow]:
    return [_unpack_greek(v) for v in GREEK.iter_unpack(_body(data, KIND_GREEKS, GREEK))]


def candle_record(data: bytes) -> Candle:
    return _unpack_candle(CANDLE.unpack(data))


def kind_of(data: bytes) -> int:
    if len(data) < HEADER.size:
        raise CodecError("Message too short")
    return data[1]


@dataclass(frozen=True, slots=True)
class MinuteReady:
    minute: int
    exchange: str
    candles: int
    greeks: int
    greeks_included: bool


def minute_headers(minute: int, exchange: str, exchanges: Iterable[str] = ()) -> dict[str, str]:
    return {
        MINUTE_HEADER: str(minute),
        EXCHANGE_HEADER: exchange,
        EXCHANGES_HEADER: ",".join(sorted(set(exchanges) | {exchange})),
    }


def encode_minute(event: MinuteReady) -> bytes:
    return json.dumps(
        {
            "minute": event.minute,
            "exchange": event.exchange,
            "candles": event.candles,
            "greeks": event.greeks,
            "greeks_included": event.greeks_included,
        },
        separators=(",", ":"),
    ).encode()


def decode_minute(data: bytes, headers: dict[str, str] | None) -> MinuteReady:
    try:
        body = json.loads(data)
        minute = body["minute"]
        exchange = body["exchange"]
        candles = body["candles"]
        greeks = body["greeks"]
        included = body["greeks_included"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise CodecError("Invalid minute event") from None
    if (
        type(minute) is not int
        or minute <= 0
        or minute % 60_000
        or not isinstance(exchange, str)
        or not exchange
        or type(candles) is not int
        or candles < 0
        or type(greeks) is not int
        or greeks < 0
        or type(included) is not bool
        or (greeks and not included)
    ):
        raise CodecError("Invalid minute event fields")
    if not headers or headers.get(MINUTE_HEADER) != str(minute) or headers.get(EXCHANGE_HEADER) != exchange:
        raise CodecError("Minute event and headers disagree")
    return MinuteReady(minute, exchange, candles, greeks, included)
