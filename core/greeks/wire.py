from __future__ import annotations

import numpy as np

from ..marketdata import codec
from ..marketdata.ticks import SEGMENT_NAMES
from .book import MinuteGreeks

RECORD = np.dtype(
    [
        ("flags", "u1"),
        ("segment", "u1"),
        ("token", "<u4"),
        ("minute", "<i8"),
        ("iv", "<f8"),
        ("delta", "<f8"),
        ("gamma", "<f8"),
        ("theta", "<f8"),
        ("vega", "<f8"),
        ("forward", "<f8"),
        ("tte", "<f8"),
    ]
)
CANDLE = np.dtype(
    [
        ("flags", "u1"),
        ("segment", "u1"),
        ("broker", "u1"),
        ("account", "<u2"),
        ("token", "<u4"),
        ("minute", "<i8"),
        ("open", "<i4"),
        ("high", "<i4"),
        ("low", "<i4"),
        ("close", "<i4"),
        ("volume", "<u8"),
        ("oi", "<u4"),
        ("ticks", "<u4"),
    ]
)

if RECORD.itemsize != codec.GREEK.size or CANDLE.itemsize != codec.CANDLE.size:
    raise ImportError("The Greeks wire layout doesn't match the codec")


def candle_array(payload: bytes) -> np.ndarray:
    return np.frombuffer(codec.candle_body(payload), dtype=CANDLE)


def candle_ids(candles: np.ndarray) -> np.ndarray:
    return candles["segment"].astype(np.int64) << 32 | candles["token"].astype(np.int64)


def records(result: MinuteGreeks) -> np.ndarray:
    out = np.empty(len(result), dtype=RECORD)
    out["flags"] = (result.model << 4) | result.source
    out["segment"] = result.ids >> 32
    out["token"] = result.ids & 0xFFFFFFFF
    out["minute"] = result.minute
    out["forward"] = result.forward
    out["tte"] = result.tte
    for name in ("iv", "delta", "gamma", "theta", "vega"):
        out[name] = getattr(result.greeks, name)
    return out


def messages(
    rows: np.ndarray, batch: int = codec.GREEK_BATCH, *, max_payload: int | None = None
) -> list[tuple[str, bytes]]:
    batch = min(batch, codec.MAX_BATCH)
    if max_payload is not None:
        batch = min(batch, (max_payload - codec.HEADER.size) // RECORD.itemsize)
    if batch < 1:
        raise ValueError("Greeks payload cannot hold a single record")
    out = []
    for segment in np.unique(rows["segment"]).tolist():
        mine = rows[rows["segment"] == segment]
        for start in range(0, len(mine), batch):
            chunk = mine[start : start + batch]
            header = codec.HEADER.pack(codec.VERSION, codec.KIND_GREEKS, len(chunk))
            out.append((SEGMENT_NAMES[segment], header + chunk.tobytes()))
    return out


def members(rows: np.ndarray) -> list[tuple[str, bytes]]:
    header = codec.HEADER.pack(codec.VERSION, codec.KIND_GREEKS, 1)
    raw = rows.tobytes()
    size = RECORD.itemsize
    segments, tokens = rows["segment"].tolist(), rows["token"].tolist()
    return [
        (f"{SEGMENT_NAMES[segment]}:{token}", header + raw[i * size : (i + 1) * size])
        for i, (segment, token) in enumerate(zip(segments, tokens, strict=True))
    ]
