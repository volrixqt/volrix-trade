from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from dataclasses import dataclass, field

import nats

from core.marketdata import codec
from core.marketdata.ticks import Candle, Tick
from core.messaging.messaging import DEFAULT_NATS_URL
from market_data.stream.hub.emit import _chunks
from market_data.stream.nats.distributor import Distributor

CONTROL = "md.bench.control"
TICK_SUBJECT = "md.tick.BENCH"
BAR_SUBJECT = "md.bar.BENCH"


@dataclass(frozen=True)
class Scenario:
    name: str
    kind: str
    rate: int
    size: int
    seconds: float
    describe: str


SCENARIOS = [
    Scenario("tick_single", "ticks", 50, 1, 5, "1 tick per message, 50 messages/s"),
    Scenario("tick_normal", "ticks", 100, 20, 10, "20 ticks per message, 2,000 ticks/s"),
    Scenario("tick_heavy", "ticks", 500, 40, 10, "40 ticks per message, 20,000 ticks/s"),
    Scenario("minute_close", "bars", 1, 1500, 20, "1,500 closed candles at once, 20 times"),
]


@dataclass
class Samples:
    transport: list[int] = field(default_factory=list)
    decode: list[int] = field(default_factory=list)
    total: list[int] = field(default_factory=list)
    records: int = 0
    bytes: int = 0


class ExampleStrategy:
    def __init__(self) -> None:
        self.last_price: dict[str, int] = {}
        self.closes: dict[str, int] = {}

    def on_ticks(self, ticks: list[Tick]) -> None:
        last = self.last_price
        for tick in ticks:
            last[tick.key] = tick.ltp

    def on_candles(self, candles: list[Candle]) -> None:
        closes = self.closes
        for candle in candles:
            if candle.final:
                closes[candle.key] = candle.close


class Listener:
    def __init__(self) -> None:
        self.strategy = ExampleStrategy()
        self.samples: dict[int, Samples] = {}
        self.finished = asyncio.Event()

    def _record(
        self, index: int, sent: int, received: int, decoded: int, done: int, count: int, size: int
    ) -> None:
        samples = self.samples.setdefault(index, Samples())
        samples.transport.append(received - sent)
        samples.decode.append(decoded - received)
        samples.total.append(done - sent)
        samples.records += count
        samples.bytes += size

    async def on_tick_message(self, msg) -> None:
        received = time.time_ns()
        ticks = codec.decode_ticks(msg.data)
        decoded = time.time_ns()
        self.strategy.on_ticks(ticks)
        done = time.time_ns()
        first = ticks[0]
        self._record(first.ltq or 0, first.recv_ts, received, decoded, done, len(ticks), len(msg.data))

    async def on_bar_message(self, msg) -> None:
        received = time.time_ns()
        candles = codec.decode_candles(msg.data)
        decoded = time.time_ns()
        self.strategy.on_candles(candles)
        done = time.time_ns()
        first = candles[0]
        self._record(first.ticks, first.minute, received, decoded, done, len(candles), len(msg.data))

    async def on_control(self, msg) -> None:
        if msg.data == b"ready":
            await msg.respond(b"yes")
        elif msg.data == b"report":
            await msg.respond(json.dumps(self.report()).encode())
            self.finished.set()

    def report(self) -> dict[str, dict]:
        out = {}
        for index, samples in sorted(self.samples.items()):
            out[str(index)] = {
                "messages": len(samples.total),
                "records": samples.records,
                "bytes": samples.bytes,
                "transport": summary(samples.transport),
                "decode": summary(samples.decode),
                "total": summary(samples.total),
            }
        return out


def summary(values: list[int]) -> dict[str, float]:
    ordered = sorted(values)
    if not ordered:
        return {}

    def at(share: float) -> float:
        return ordered[min(int(len(ordered) * share), len(ordered) - 1)] / 1000

    return {"p50": at(0.5), "p90": at(0.9), "p99": at(0.99), "max": ordered[-1] / 1000}


def nats_url() -> str:
    return os.environ.get("NATS_URL", DEFAULT_NATS_URL).strip() or DEFAULT_NATS_URL


async def listen() -> None:
    nc = await nats.connect(nats_url(), name="latency-strategy")
    listener = Listener()
    await nc.subscribe(TICK_SUBJECT, cb=listener.on_tick_message)
    await nc.subscribe(BAR_SUBJECT, cb=listener.on_bar_message)
    await nc.subscribe(CONTROL, cb=listener.on_control)
    await nc.flush()
    await listener.finished.wait()
    await nc.drain()


def tick_batch(index: int, size: int) -> list[Tick]:
    stamp = time.time_ns()
    return [
        Tick(
            key=f"NSE_FO:{64000 + n}",
            ts=stamp // 1_000_000,
            ltt=stamp // 1_000_000,
            recv_ts=stamp,
            ltp=2551430 + n,
            ltq=index,
            volume=1_250_000 + n,
            atp=2550125,
            oi=8_400_000,
            source="kite#1",
        )
        for n in range(size)
    ]


def candle_burst(index: int, size: int) -> list[Candle]:
    stamp = time.time_ns()
    return [
        Candle(
            key=f"NSE_FO:{64000 + n}",
            minute=stamp,
            open=18550,
            high=18700,
            low=18500,
            close=18650 + n,
            volume=975,
            oi=8_400_000,
            ticks=index,
            source="kite#1",
            final=True,
        )
        for n in range(size)
    ]


async def publish(scenarios: list[Scenario]) -> dict[str, dict]:
    nc = await nats.connect(nats_url(), name="latency-publisher")
    distributor = Distributor(nc)
    runner = asyncio.create_task(distributor.run())
    for _ in range(100):
        try:
            await nc.request(CONTROL, b"ready", timeout=0.3)
            break
        except Exception:
            await asyncio.sleep(0.2)
    else:
        raise SystemExit("No strategy listener answered on NATS.")
    loop = asyncio.get_running_loop()
    for index, scenario in enumerate(scenarios, start=1):
        gap = 1 / scenario.rate
        rounds = int(scenario.rate * scenario.seconds)
        due = loop.time()
        for _ in range(rounds):
            if scenario.kind == "ticks":
                distributor.publish(TICK_SUBJECT, codec.encode_ticks(tick_batch(index, scenario.size)))
            else:
                for chunk in _chunks(candle_burst(index, scenario.size), codec.MAX_BATCH):
                    distributor.publish(BAR_SUBJECT, codec.encode_candles(chunk))
            due += gap
            await asyncio.sleep(max(due - loop.time(), 0))
        await distributor.drain()
        await nc.flush()
        await asyncio.sleep(0.5)
    reply = await nc.request(CONTROL, b"report", timeout=10)
    runner.cancel()
    await nc.drain()
    measured = json.loads(reply.data)
    return {scenario.name: measured.get(str(index), {}) for index, scenario in enumerate(scenarios, start=1)}


def show(results: dict[str, dict], scenarios: list[Scenario]) -> None:
    print("times in microseconds (1,000 microseconds = 1 millisecond)")
    for scenario in scenarios:
        row = results.get(scenario.name) or {}
        if not row:
            print(f"{scenario.name}: nothing received")
            continue
        size = row["bytes"] / row["messages"]
        print(f"\n{scenario.name}: {scenario.describe}")
        print(f"  messages {row['messages']}, records {row['records']}, {size:.0f} bytes per message")
        for part, label in (
            ("transport", "publish to strategy callback"),
            ("decode", "decode in the strategy"),
            ("total", "publish to strategy done"),
        ):
            s = row[part]
            print(
                f"  {label:<30} p50 {s['p50']:>8.0f}  p90 {s['p90']:>8.0f}  p99 {s['p99']:>8.0f}  max {s['max']:>8.0f}"
            )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["strategy", "publisher", "local"])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.role == "strategy":
        await listen()
        return
    listener = asyncio.create_task(listen()) if args.role == "local" else None
    results = await publish(SCENARIOS)
    if listener:
        await listener
    if args.json:
        print(json.dumps(results))
    else:
        show(results, SCENARIOS)


if __name__ == "__main__":
    asyncio.run(main())
