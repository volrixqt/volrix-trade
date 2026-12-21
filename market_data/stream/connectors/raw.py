from __future__ import annotations

import json
import struct

from core.marketdata.codec import decode_ticks, encode_ticks
from core.marketdata.ticks import TickBatch

RAW_SUBJECT = "md.raw.{account}"
HEAD = struct.Struct("<HI")


def encode_batch(batch: TickBatch) -> bytes:
    meta = json.dumps({"c": batch.connection, "a": batch.account}).encode()
    return HEAD.pack(len(meta), batch.epoch) + meta + encode_ticks(batch.ticks)


def decode_batch(data: bytes) -> TickBatch:
    size, epoch = HEAD.unpack_from(data)
    meta = json.loads(data[HEAD.size : HEAD.size + size])
    return TickBatch(str(meta["c"]), int(meta["a"]), epoch, decode_ticks(data[HEAD.size + size :]))


async def feed_from_nats(nc, sink, accounts: str = "*"):
    async def on(message) -> None:
        sink.put(decode_batch(message.data))

    return await nc.subscribe(RAW_SUBJECT.format(account=accounts), cb=on)
