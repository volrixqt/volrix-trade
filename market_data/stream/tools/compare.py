from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from core.marketdata import store
from core.marketdata.ticks import Candle, rupees, split_key
from core.scheduling.market_calendar import IST, Calendar

from ..candles.clock import SessionClock
from .replay import frames, replay

PRICES = ("open", "high", "low", "close")
FIELDS = (*PRICES, "volume", "oi")
Candles = dict[tuple[str, int], Candle]


def clock(minute: int) -> str:
    return datetime.fromtimestamp(minute / 1000, IST).strftime("%H:%M")


def from_capture(path: Path) -> tuple[Candles, str]:
    result = replay(frames(path), SessionClock(Calendar()))
    candles = {(c.key, c.minute): c for c in result.candles}
    if not candles:
        return {}, path.name
    minutes = sorted({minute for _, minute in candles})
    whole = set(minutes[1:-1])
    source = next(iter(candles.values())).source
    return {k: c for k, c in candles.items() if k[1] in whole}, source or path.name


async def from_redis(keys: list[str], minutes: set[int]) -> Candles:
    redis = store.connect(store.redis_url())
    try:
        day = store.candle_day(min(minutes))
        rows = await store.day_candles(redis, day, keys)
    finally:
        await redis.aclose()
    return {(c.key, c.minute): c for c in rows if c.minute in minutes}


def describe(candle: Candle) -> str:
    prices = "/".join(f"{rupees(getattr(candle, name)):g}" for name in PRICES)
    return f"{prices} vol {candle.volume} oi {candle.oi} ticks {candle.ticks}"


def report(name: str, reference: Candles, other: Candles, examples: int) -> None:
    minutes = {minute for _, minute in reference} & {minute for _, minute in other}
    keys = {key for key, _ in other}
    mine = {k: c for k, c in reference.items() if k[1] in minutes and k[0] in keys}
    theirs = {k: c for k, c in other.items() if k[1] in minutes}
    both = sorted(set(mine) & set(theirs))
    if not minutes:
        print(f"\n== {name}: no minute in common with the reference")
        return
    print(
        f"\n== {name}: {clock(min(minutes))}-{clock(max(minutes))}, {len(keys)} instruments, "
        f"candles in both {len(both)}, only in reference {len(set(mine) - set(theirs))}, "
        f"only in {name} {len(set(theirs) - set(mine))}"
    )
    by_segment: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    differing = []
    for key in both:
        a, b = mine[key], theirs[key]
        counts = by_segment[split_key(key[0])[0]]
        counts["candles"] += 1
        same_prices = True
        for field in FIELDS:
            if getattr(a, field) == getattr(b, field):
                counts[field] += 1
            elif field in PRICES:
                same_prices = False
        counts["prices"] += same_prices
        counts["reference volume"] += a.volume
        counts["volume here"] += b.volume
        if not same_prices or a.volume != b.volume:
            differing.append((abs(a.volume - b.volume), key))
    for segment, counts in sorted(by_segment.items()):
        total = counts["candles"]
        parts = ", ".join(f"{field} {counts[field]}" for field in (*FIELDS, "prices"))
        print(f"  {segment}: {total} candles; identical: {parts}")
        print(f"    total volume: reference {counts['reference volume']:,}, {name} {counts['volume here']:,}")
    for _, key in sorted(differing, reverse=True)[:examples]:
        print(f"  {key[0]} {clock(key[1])}: reference {describe(mine[key])} | {name} {describe(theirs[key])}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m market_data.stream.tools.compare")
    parser.add_argument("reference", type=Path)
    parser.add_argument("others", type=Path, nargs="*")
    parser.add_argument("--redis", action="store_true")
    parser.add_argument("--examples", type=int, default=5)
    args = parser.parse_args()
    reference, name = from_capture(args.reference)
    if not reference:
        raise SystemExit("The reference capture holds no whole minute of candles.")
    minutes = {minute for _, minute in reference}
    print(
        f"reference {name}: {len(reference)} candles, {len({k for k, _ in reference})} instruments, "
        f"{clock(min(minutes))}-{clock(max(minutes))}"
    )
    for path in args.others:
        other, source = from_capture(path)
        report(source, reference, other, args.examples)
    if args.redis:
        stored = asyncio.run(from_redis(sorted({key for key, _ in reference}), minutes))
        by_source: dict[str, Candles] = defaultdict(dict)
        for key, candle in stored.items():
            by_source[f"service via {candle.source or 'unknown'}"][key] = candle
        for source, candles in sorted(by_source.items()):
            report(source, reference, candles, args.examples)
        if not stored:
            print("\n== service: no candles in Redis for these instruments and minutes")


if __name__ == "__main__":
    main()
