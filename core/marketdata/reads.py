from __future__ import annotations

import json
import struct
import zlib
from collections.abc import Iterable
from typing import Any

from .codec import CANDLE, HEADER, CodecError, decode_candles, decode_greeks, encode_candles, encode_greeks
from .ticks import Candle, GreekRow

MAX_KEYS = 500
MAX_ROWS = 20_000
LEVEL = 6
LENGTH = struct.Struct("<I")


def candles_request(
    keys: Iterable[str],
    start: str | int,
    end: str | int | None = None,
    after: tuple[str, int] | None = None,
    limit: int = MAX_ROWS,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"keys": list(keys), "start": start, "end": end, "limit": limit}
    if after is not None:
        payload["after"] = [after[0], after[1]]
    return payload


def encode_reply(
    meta: dict[str, Any], candles: Iterable[Candle] = (), greeks: Iterable[GreekRow] = ()
) -> bytes:
    head = json.dumps(meta, separators=(",", ":"), default=str).encode()
    body = encode_candles(candles) + encode_greeks(greeks)
    return zlib.compress(LENGTH.pack(len(head)) + head + body, LEVEL)


def decode_reply(data: bytes) -> tuple[dict[str, Any], list[Candle], list[GreekRow]]:
    try:
        raw = zlib.decompress(data)
        (size,) = LENGTH.unpack_from(raw)
        meta = json.loads(raw[LENGTH.size : LENGTH.size + size])
    except (zlib.error, struct.error, ValueError) as exc:
        raise CodecError(f"Bad history reply ({type(exc).__name__})") from None
    if not isinstance(meta, dict):
        raise CodecError("Bad history reply header")
    rest = raw[LENGTH.size + size :]
    if not rest:
        return meta, [], []
    if len(rest) < HEADER.size:
        raise CodecError("History reply too short")
    cut = HEADER.size + HEADER.unpack_from(rest)[2] * CANDLE.size
    return meta, decode_candles(rest[:cut]), decode_greeks(rest[cut:])


PART_ROOM = 4096
BODY_LEVEL = 1


def compress_body(body: bytes) -> bytes:
    return zlib.compress(body, BODY_LEVEL)


def split_body(data: bytes, size: int) -> list[bytes]:
    size = max(1, size)
    return [data[n : n + size] for n in range(0, len(data), size)] or [b""]


def encode_part(head: dict[str, Any], part: bytes = b"") -> bytes:
    text = json.dumps(head, separators=(",", ":"), default=str).encode()
    return LENGTH.pack(len(text)) + text + part


def decode_part(data: bytes) -> tuple[dict[str, Any], bytes]:
    try:
        (size,) = LENGTH.unpack_from(data)
        head = json.loads(data[LENGTH.size : LENGTH.size + size])
    except (struct.error, ValueError) as exc:
        raise CodecError(f"Bad history reply ({type(exc).__name__})") from None
    if not isinstance(head, dict):
        raise CodecError("Bad history reply header")
    return head, data[LENGTH.size + size :]
