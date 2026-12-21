from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import multiprocessing
import os
import statistics
import time
from collections import defaultdict
from itertools import groupby

from core.marketdata import codec
from core.marketdata.ticks import Tick, split_key


def load(path: str) -> list[list[Tick]]:
    with gzip.open(path, "rt") as handle:
        ticks = [Tick.from_dict(json.loads(line)) for line in handle]
    return [list(group) for _, group in groupby(ticks, key=lambda t: t.recv_ts)]


def _optional(name: str):
    try:
        return __import__(name)
    except ImportError:
        return None


def _row(tick: Tick) -> list:
    return [
        tick.key,
        tick.ts,
        tick.ltt,
        tick.recv_ts,
        tick.ltp,
        tick.ltq,
        tick.volume,
        tick.atp,
        tick.oi,
        tick.bid,
        tick.ask,
        tick.bid_qty,
        tick.ask_qty,
        tick.source,
    ]


def _from_row(row: list) -> Tick:
    return Tick(*row)


def formats() -> dict[str, tuple]:
    out = {
        "struct": (codec.encode_tick, codec.encode_ticks, codec.decode_ticks, codec.decode_ticks),
        "json": (
            lambda t: json.dumps(t.to_dict(), separators=(",", ":")).encode(),
            lambda ts: json.dumps([t.to_dict() for t in ts], separators=(",", ":")).encode(),
            lambda b: [Tick.from_dict(json.loads(b))],
            lambda b: [Tick.from_dict(d) for d in json.loads(b)],
        ),
    }
    msgpack = _optional("msgpack")
    if msgpack is not None:
        out["msgpack"] = (
            lambda t: msgpack.packb(_row(t)),
            lambda ts: msgpack.packb([_row(t) for t in ts]),
            lambda b: [_from_row(msgpack.unpackb(b))],
            lambda b: [_from_row(r) for r in msgpack.unpackb(b)],
        )
    return out


def _time(fn, items, repeat: int = 3) -> float:
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        for item in items:
            fn(item)
        best = min(best, time.perf_counter() - start)
    return best


def codecs(frames: list[list[Tick]]) -> list[dict]:
    ticks = [t for f in frames for t in f]
    n = len(ticks)
    results = []
    for name, (one, many, decode_one, decode_many) in formats().items():
        singles = [one(t) for t in ticks]
        batches = [many(f) for f in frames]
        results.append(
            {
                "format": name,
                "single_bytes": round(sum(map(len, singles)) / n, 1),
                "batch_bytes": round(sum(map(len, batches)) / n, 1),
                "single_encode_us": round(_time(one, ticks) / n * 1e6, 2),
                "batch_encode_us": round(_time(many, frames) / n * 1e6, 2),
                "single_decode_us": round(_time(decode_one, singles) / n * 1e6, 2),
                "batch_decode_us": round(_time(decode_many, batches) / n * 1e6, 2),
            }
        )
    return results


def compression(frames: list[list[Tick]]) -> list[dict]:
    payloads = [codec.encode_ticks(f) for f in frames]
    singles = [codec.encode_tick(t) for f in frames for t in f]
    n = len(singles)
    out = []
    lz4 = _optional("lz4.frame")
    zstd = _optional("zstandard")
    candidates = []
    if lz4 is not None:
        import lz4.frame as lz4frame

        candidates.append(("lz4", lz4frame.compress, lz4frame.decompress))
    if zstd is not None:
        import zstandard

        comp = zstandard.ZstdCompressor(level=1)
        dec = zstandard.ZstdDecompressor()
        candidates.append(("zstd-1", comp.compress, dec.decompress))
    for name, compress, decompress in candidates:
        packed = [compress(p) for p in payloads]
        packed_single = [compress(p) for p in singles]
        out.append(
            {
                "codec": name,
                "batch_bytes_per_tick": round(sum(map(len, packed)) / n, 1),
                "single_bytes_per_tick": round(sum(map(len, packed_single)) / n, 1),
                "compress_us_per_tick": round(_time(compress, payloads) / n * 1e6, 2),
                "decompress_us_per_tick": round(_time(decompress, packed) / n * 1e6, 2),
            }
        )
    return out


def _subject(tick: Tick) -> str:
    segment, token = split_key(tick.key)
    return f"bench.tick.{segment}.{token}"


async def _subscriber(url: str, mode: str, fmt: str, expected: int, ready, out) -> None:
    import nats

    decode = formats()[fmt][3 if mode == "batch" else 2]
    nc = await nats.connect(url, name="bench-sub")
    latencies: list[int] = []
    done = asyncio.Event()

    async def on(message) -> None:
        now = time.time_ns() // 1000
        for tick in decode(message.data):
            latencies.append(now - tick.recv_ts)
        if len(latencies) >= expected:
            done.set()

    await nc.subscribe("bench.>", cb=on, pending_msgs_limit=1_000_000, pending_bytes_limit=1 << 30)
    await nc.flush()
    ready.set()
    try:
        await asyncio.wait_for(done.wait(), 120)
    except TimeoutError:
        pass
    await nc.close()
    out.put(latencies)


def _subscribe_process(url, mode, fmt, expected, ready, out) -> None:
    asyncio.run(_subscriber(url, mode, fmt, expected, ready, out))


async def _publish(url: str, frames: list[list[Tick]], mode: str, fmt: str, rate: float) -> dict:
    import nats

    one, many = formats()[fmt][:2]
    nc = await nats.connect(url, name="bench-pub", pending_size=64 * 1024 * 1024)
    gap = 1 / rate if rate else 0
    cpu = 0.0
    start = time.perf_counter()
    for index, frame in enumerate(frames):
        if gap:
            target = start + index * gap
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
        began = time.process_time()
        now = time.time_ns() // 1000
        for tick in frame:
            tick.recv_ts = now
        if mode == "batch":
            groups = defaultdict(list)
            for tick in frame:
                groups[split_key(tick.key)[0]].append(tick)
            for segment, items in groups.items():
                await nc.publish(f"bench.ticks.{segment}", many(items))
        else:
            for tick in frame:
                await nc.publish(_subject(tick), one(tick))
        cpu += time.process_time() - began
    await nc.flush()
    elapsed = time.perf_counter() - start
    await nc.close()
    return {"publish_cpu_s": cpu, "elapsed_s": elapsed}


def end_to_end(url: str, frames: list[list[Tick]], rate: float) -> list[dict]:
    ctx = multiprocessing.get_context("spawn")
    expected = sum(len(f) for f in frames)
    results = []
    for fmt in formats():
        for mode in ("single", "batch"):
            ready, out = ctx.Event(), ctx.Queue()
            proc = ctx.Process(target=_subscribe_process, args=(url, mode, fmt, expected, ready, out))
            proc.start()
            ready.wait(30)
            copies = [[Tick(**{s: getattr(t, s) for s in Tick.__slots__}) for t in f] for f in frames]
            stats = asyncio.run(_publish(url, copies, mode, fmt, rate))
            latencies = sorted(out.get(timeout=180))
            proc.join(10)
            got = len(latencies)
            results.append(
                {
                    "format": fmt,
                    "mode": mode,
                    "received": got,
                    "p50_us": latencies[got // 2] if got else None,
                    "p99_us": latencies[int(got * 0.99)] if got else None,
                    "max_us": latencies[-1] if got else None,
                    "mean_us": round(statistics.fmean(latencies)) if got else None,
                    "publish_cpu_us_per_tick": round(stats["publish_cpu_s"] / expected * 1e6, 2),
                }
            )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m market_data.stream.tools.bench")
    parser.add_argument("ticks")
    parser.add_argument("--nats", default=os.environ.get("NATS_URL", "nats://nats:4222"))
    parser.add_argument("--frames", type=int, default=1588)
    parser.add_argument("--rate", type=float, default=200.0)
    parser.add_argument("--no-nats", action="store_true")
    args = parser.parse_args()
    frames = load(args.ticks)
    ticks = sum(len(f) for f in frames)
    report = {
        "frames": len(frames),
        "ticks": ticks,
        "ticks_per_frame": round(ticks / len(frames), 1),
        "codecs": codecs(frames),
        "compression": compression(frames),
    }
    if not args.no_nats:
        report["nats"] = end_to_end(args.nats, frames[: args.frames], args.rate)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
