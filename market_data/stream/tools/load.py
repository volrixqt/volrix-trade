from __future__ import annotations

import argparse
import asyncio
import cProfile
import gc
import json
import multiprocessing
import os
import pstats
import random
import struct
import sys
import tempfile
import time
import tracemalloc
from collections import defaultdict, deque
from datetime import date, datetime
from datetime import time as clock_time

import psutil

from core.marketdata.codec import HEADER, TICK, segment_code
from core.marketdata.plan import BrokerToken, PlanAccount, PlannedInstrument, StreamPlan
from core.marketdata.settings import MarketDataSettings
from core.scheduling.market_calendar import IST
from core.security import signing

from ..config.control import SWITCH_INTERVAL
from ..connectors import protowire as pw
from ..connectors.angelone import EXCHANGE_TYPES, AngelOneConnector
from ..connectors.base import STREAMING
from ..connectors.kite import KiteConnector
from ..connectors.nubra import NubraConnector
from ..control.service import StreamService

try:
    import uvloop
except ImportError:
    uvloop = None

KITE, ANGEL, NUBRA = 1, 2, 3
BROKERS = {KITE: "kite", ANGEL: "angelone", NUBRA: "nubra"}
DAY = date(2026, 11, 19)
START = clock_time(10, 0, 50)

KITE_FULL = struct.Struct(">IiIiIIIiiiiIIIII")
KITE_INDEX = struct.Struct(">IiiiiiiI")
KITE_DEPTH = struct.Struct(">iih2x")
ANGEL_HEAD = struct.Struct("<BB25sqqq")
ANGEL_QUOTE = struct.Struct("<qqqddqqqq")
ANGEL_SNAP = struct.Struct("<qqd")
ANGEL_LEVEL = struct.Struct("<Hqqh")
ANGEL_TAIL = struct.Struct("<qqqq")
NUBRA_KIND = "type.googleapis.com/protos.bench.BatchWebSocketOrderbookMessage"
TICK_PREFIX = b"md.tick."
INFO = (
    b'INFO {"server_id":"bench","server_name":"bench","version":"2.10.0","proto":1,'
    b'"host":"127.0.0.1","port":4222,"headers":true,"max_payload":1048576}\r\n'
)


class Instrument:
    __slots__ = (
        "key",
        "account",
        "segment",
        "token",
        "broker_token",
        "lot",
        "ltp",
        "volume",
        "oi",
        "ltt",
        "index",
    )

    def __init__(self, key, account, segment, token, broker_token, lot, ltp, index=False):
        self.key = key
        self.account = account
        self.segment = segment
        self.token = token
        self.broker_token = broker_token
        self.lot = lot
        self.ltp = ltp
        self.volume = 0
        self.oi = 0
        self.ltt = 0
        self.index = index


def universe(total: int, rng: random.Random) -> list[Instrument]:
    scale = total / 8060
    kite = max(3, round(3060 * scale))
    angel_bse = round(2800 * scale)
    angel_mcx = round(200 * scale)
    nubra = max(0, total - kite - angel_bse - angel_mcx)
    out = [
        Instrument("NSE_INDEX:26000", KITE, "NSE_INDEX", 26000, str(256265), 1, 2_600_000, True),
        Instrument("NSE_INDEX:26009", KITE, "NSE_INDEX", 26009, str(260105), 1, 5_900_000, True),
        Instrument("BSE_INDEX:1", KITE, "BSE_INDEX", 1, str(265), 1, 8_500_000, True),
    ]
    for n in range(kite - 3):
        token = 40_000 + n
        out.append(
            Instrument(f"NSE_FO:{token}", KITE, "NSE_FO", token, str((token << 8) | 2), 75, _premium(rng))
        )
    for n in range(angel_bse):
        token = 1_100_000 + n
        out.append(Instrument(f"BSE_FO:{token}", ANGEL, "BSE_FO", token, str(token), 20, _premium(rng)))
    for n in range(angel_mcx):
        token = 450_000 + n
        out.append(Instrument(f"MCX_FO:{token}", ANGEL, "MCX_FO", token, str(token), 100, _premium(rng)))
    for n in range(nubra):
        token = 70_000 + n
        out.append(Instrument(f"NSE_FO:{token}", NUBRA, "NSE_FO", token, str(900_000 + n), 75, _premium(rng)))
    return out


def _premium(rng: random.Random) -> int:
    return rng.randrange(50, 50_000) * 5


def plan_of(items: list[Instrument], backups: bool) -> StreamPlan:
    accounts = {a: PlanAccount(a, BROKERS[a], BROKERS[a]) for a in BROKERS}
    others = {KITE: NUBRA, ANGEL: KITE, NUBRA: ANGEL}
    planned = []
    for item in items:
        exchange = item.segment.partition("_")[0]
        token = BrokerToken(item.broker_token, exchange, item.key, item.lot)
        planned.append(
            PlannedInstrument(
                item.key,
                item.key,
                item.account,
                others[item.account] if backups else None,
                False,
                {BROKERS[item.account]: token},
            )
        )
    return StreamPlan(DAY.isoformat(), "bench", accounts, planned)


def offline(base):
    class Offline(base):
        async def start(self) -> None:
            if self.parser is None or self.parser.done():
                self.epoch = 1
                self.state = STREAMING
                self.connected_since = time.monotonic()
                self.parser = asyncio.create_task(self._parse_loop(), name=f"parser {self.name}")

        async def stop(self) -> None:
            if self.parser is not None:
                self.parser.cancel()
                await asyncio.gather(self.parser, return_exceptions=True)
            self.parser = None
            self.state = "stopped"

    Offline.__name__ = base.__name__
    return Offline


FACTORIES = {
    "kite": offline(KiteConnector),
    "angelone": offline(AngelOneConnector),
    "nubra": offline(NubraConnector),
}


class Ticks:
    def __init__(self, items: list[Instrument], rates: dict[int, float], seconds: float, rng: random.Random):
        self.rng = rng
        self.events: list[tuple[float, Instrument, bool]] = []
        for account, rate in rates.items():
            pool = [i for i in items if i.account == account]
            if not pool or rate <= 0:
                continue
            weights = [1.0 / (1 + rank / 40) for rank in range(len(pool))]
            rng.shuffle(pool)
            count = int(rate * seconds)
            times = sorted(rng.uniform(0, seconds) for _ in range(count))
            chosen = rng.choices(pool, weights=weights, k=count)
            for at, item in zip(times, chosen, strict=True):
                self.events.append((at, item, rng.random() < 0.45))
        self.events.sort(key=lambda e: e[0])


def kite_packet(item: Instrument, at_ms: int, traded: bool, rng: random.Random) -> bytes:
    seconds = at_ms // 1000
    if item.index:
        item.ltp += rng.randrange(-200, 201)
        return KITE_INDEX.pack(
            int(item.broker_token), item.ltp, item.ltp, item.ltp, item.ltp, item.ltp, 0, seconds
        )
    _move(item, traded, rng, seconds)
    bid, ask = item.ltp - 5, item.ltp + 5
    head = KITE_FULL.pack(
        int(item.broker_token),
        item.ltp,
        item.lot if traded else 0,
        item.ltp,
        item.volume,
        1000,
        1200,
        item.ltp,
        item.ltp,
        item.ltp,
        item.ltp,
        item.ltt,
        item.oi,
        item.oi,
        item.oi,
        seconds,
    )
    bids = KITE_DEPTH.pack(rng.randrange(1, 50) * item.lot, bid, 3) + KITE_DEPTH.pack(0, 0, 0) * 4
    asks = KITE_DEPTH.pack(rng.randrange(1, 50) * item.lot, ask, 2) + KITE_DEPTH.pack(0, 0, 0) * 4
    return head + bids + asks


def kite_frame(packets: list[bytes]) -> bytes:
    return struct.pack(">H", len(packets)) + b"".join(struct.pack(">H", len(p)) + p for p in packets)


def angel_frame(item: Instrument, at_ms: int, traded: bool, rng: random.Random) -> bytes:
    _move(item, traded, rng, at_ms // 1000)
    exchange = EXCHANGE_TYPES[item.segment]
    ltp = item.ltp
    data = ANGEL_HEAD.pack(3, exchange, item.broker_token.encode(), rng.randrange(1 << 40), at_ms, ltp)
    data += ANGEL_QUOTE.pack(item.lot if traded else 0, ltp, item.volume, 1500.0, 2500.0, ltp, ltp, ltp, ltp)
    data += ANGEL_SNAP.pack(item.ltt, item.oi * (item.lot if item.segment == "MCX_FO" else 1), 1.7e308)
    buys = [ANGEL_LEVEL.pack(1, item.lot * 3, ltp - 5, 3)] + [ANGEL_LEVEL.pack(1, 0, 0, 0)] * 4
    sells = [ANGEL_LEVEL.pack(0, item.lot * 2, ltp + 5, 2)] + [ANGEL_LEVEL.pack(0, 0, 0, 0)] * 4
    return data + b"".join(buys + sells) + ANGEL_TAIL.pack(ltp * 2, ltp // 2, ltp, ltp)


def nubra_row(item: Instrument, at_ms: int, traded: bool, rng: random.Random) -> bytes:
    _move(item, traded, rng, at_ms // 1000)
    ltp = item.ltp
    body = pw.put(1, 1) + pw.put(2, at_ms * 1_000_000)
    body += pw.put(3, pw.put(1, ltp - 5) + pw.put(2, item.lot * 4) + pw.put(3, 2))
    body += pw.put(4, pw.put(1, ltp + 5) + pw.put(2, item.lot * 3) + pw.put(3, 1))
    body += pw.put(5, ltp) + pw.put(6, item.lot if traded else 0) + pw.put(7, item.volume)
    return body + pw.put(8, int(item.broker_token))


def nubra_frame(rows: list[bytes]) -> bytes:
    batch = pw.put(1, 1795267490855341633) + b"".join(pw.put(2, row) for row in rows)
    return pw.put(1, "orderbook") + pw.put(2, pw.put(1, NUBRA_KIND) + pw.put(2, batch))


def _move(item: Instrument, traded: bool, rng: random.Random, seconds: int) -> None:
    if traded:
        item.ltp = max(5, item.ltp + rng.randrange(-4, 5) * 5)
        item.volume += item.lot * rng.randrange(1, 20)
        item.ltt = seconds
        item.oi = max(0, item.oi + rng.randrange(-5, 6) * item.lot)


class Frame:
    __slots__ = ("due", "connector", "data", "keys", "sent")

    def __init__(self, due: float, connector, data: bytes) -> None:
        self.due = due
        self.connector = connector
        self.data = data
        self.keys: list[tuple] = []
        self.sent = 0


def frames_of(ticks: Ticks, pool, base_ms: int, kite_per_s: float, nubra_per_s: float) -> list[Frame]:
    rng = ticks.rng
    out: list[Frame] = []
    open_frames: dict[object, tuple[float, list[bytes]]] = {}
    cadence = {KITE: 1.0 / kite_per_s, NUBRA: 1.0 / nubra_per_s}

    def close(connector) -> None:
        found = open_frames.pop(connector, None)
        if found is None:
            return
        due, parts = found
        data = kite_frame(parts) if connector.broker == "kite" else nubra_frame(parts)
        out.append(Frame(due, connector, data))

    for at, item, traded in ticks.events:
        connector = pool.connector_of(item.account, item.key)
        if connector is None:
            continue
        lag = rng.randrange(10, 80)
        at_ms = base_ms + int(at * 1000) - lag
        if item.account == ANGEL:
            out.append(Frame(at, connector, angel_frame(item, at_ms, traded, rng)))
            continue
        slot = cadence[item.account]
        due = (int(at / slot) + 1) * slot
        found = open_frames.get(connector)
        if found is not None and found[0] != due:
            close(connector)
            found = None
        if found is None:
            found = open_frames[connector] = (due, [])
        part = (
            kite_packet(item, at_ms, traded, rng)
            if item.account == KITE
            else nubra_row(item, at_ms, traded, rng)
        )
        found[1].append(part)
    for connector in list(open_frames):
        close(connector)
    out.sort(key=lambda f: f.due)
    for frame in out:
        for tick in frame.connector.parse(frame.data, base_ms + int(frame.due * 1000)):
            frame.keys.append(_tick_key(segment_code(tick.key), int(tick.key.partition(":")[2]), tick))
    return out


def _tick_key(segment: int, token: int, tick) -> tuple:
    return (segment, token, tick.ts or 0, tick.ltp, tick.volume or 0)


def _record_key(record: tuple) -> tuple:
    return (record[1], record[4], record[5], record[8], record[10])


def serve(conn) -> None:
    asyncio.run(_serve(conn))


async def _serve(conn) -> None:
    received: list[tuple] = []
    done = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(INFO)
        buffer = bytearray()
        iterate = TICK.iter_unpack
        while True:
            chunk = await reader.read(1 << 20)
            if not chunk:
                break
            now = time.perf_counter_ns()
            buffer += chunk
            position = 0
            while True:
                end = buffer.find(b"\r\n", position)
                if end < 0:
                    break
                line = bytes(buffer[position:end])
                if line.startswith((b"PUB ", b"HPUB ")):
                    parts = line.split()
                    size = int(parts[-1])
                    start = end + 2
                    if len(buffer) < start + size + 2:
                        break
                    if parts[1].startswith(TICK_PREFIX):
                        skip = int(parts[-2]) if line.startswith(b"HPUB") else 0
                        body = bytes(buffer[start + skip + HEADER.size : start + size])
                        for record in iterate(body):
                            received.append((_record_key(record), now))
                    position = start + size + 2
                    continue
                if line == b"PING":
                    writer.write(b"PONG\r\n")
                position = end + 2
            del buffer[:position]
        writer.close()
        done.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    conn.send(server.sockets[0].getsockname()[1])
    async with server:
        await done.wait()
    conn.send(received)
    conn.close()


class NullNats:
    max_payload = 1024 * 1024

    def __init__(self) -> None:
        self.received: list[tuple] = []
        self.messages: list[tuple[bytes, int]] = []

    async def publish(self, subject: str, payload: bytes = b"", reply: str = "", headers=None) -> None:
        if subject.startswith("md.tick."):
            self.messages.append((payload, time.perf_counter_ns()))

    def collect(self) -> list[tuple]:
        out = []
        for payload, at in self.messages:
            for record in TICK.iter_unpack(payload[HEADER.size :]):
                out.append((_record_key(record), at))
        return out

    async def close(self) -> None:
        return None


class NullRedis:
    async def get(self, name):
        return None

    async def eval(self, script, numkeys, *items):
        return numkeys


def percentile(values: list[float], share: float) -> float:
    if not values:
        return 0.0
    return values[min(len(values) - 1, int(len(values) * share))]


async def run(args) -> dict:
    rng = random.Random(args.seed)
    process = psutil.Process()
    tracing = args.trace
    if tracing:
        tracemalloc.start(1)
    folder = tempfile.mkdtemp(prefix="stream-load-") if args.files else None
    os.environ.setdefault("VOLRIX_SERVICE_KEY", "stream-load-benchmark")
    child = None
    if args.nats:
        context = multiprocessing.get_context("spawn")
        parent_end, child_end = context.Pipe()
        child = context.Process(target=serve, args=(child_end,), daemon=True)
        child.start()
        port = parent_end.recv()
        import nats

        nc = await nats.connect(
            f"nats://127.0.0.1:{port}",
            name="stream",
            connect_timeout=5,
            max_reconnect_attempts=0,
            pending_size=64 * 1024 * 1024,
        )
        signing.install(nc)
    else:
        nc = NullNats()
    service = StreamService(nc, NullRedis(), None, folder)
    service.pool.factories = FACTORIES
    service.hub.greeks = None
    settings = MarketDataSettings(greeks=False)
    service.settings = settings
    service.hub.settings = settings
    base = datetime.combine(DAY, START, IST)
    base_ms = int(base.timestamp() * 1000)
    origin: list[float] = []

    def wall_ms() -> int:
        return base_ms + int((time.perf_counter() - origin[0]) * 1000) if origin else base_ms

    service.hub.wall_ms = wall_ms

    items = universe(args.instruments, rng)
    plan = plan_of(items, args.backups)
    rss_before = process.memory_info().rss
    traced_before = tracemalloc.get_traced_memory()[0] if tracing else 0
    await service.hub.load(plan)
    service.plan = plan
    service.segments = plan.segments
    service.running = True
    service.state = "streaming"
    service.scheduled_on = service.open_exchanges(base)
    rss_loaded = process.memory_info().rss
    traced_loaded = tracemalloc.get_traced_memory()[0] if tracing else 0

    total = args.rate
    rates = {KITE: total * 750 / 1900, ANGEL: total * 650 / 1900, NUBRA: total * 500 / 1900}
    ticks = Ticks(items, rates, args.seconds, rng)
    frames = frames_of(ticks, service.pool, base_ms, args.kite_frames, args.nubra_frames)
    del ticks
    expected = sum(len(f.keys) for f in frames)

    async def follow() -> None:
        while True:
            await asyncio.sleep(1.0)
            now = datetime.fromtimestamp(service.hub.wall_ms() / 1000, IST)
            await service.follow(now)

    gc.collect()
    gc.freeze()
    hub = service.hub
    tasks = [
        asyncio.create_task(coro)
        for coro in (
            hub.run_input(),
            hub.run_timer(),
            hub.run_closer(),
            hub.run_arbiter(),
            service.distributor.run(),
            service.redis.run(),
            service.archive.run(),
            service.publish_status(),
            service.watch_loop(),
            follow(),
        )
    ]
    gc_before = gc.get_stats()[0]["collections"]
    profiler = cProfile.Profile() if args.cprofile else None
    cpu = time.process_time()
    wall = time.perf_counter()
    origin.append(time.perf_counter())
    started = origin[0]
    if profiler is not None:
        profiler.enable()
    index = 0
    count = len(frames)
    while index < count:
        elapsed = time.perf_counter() - started
        while index < count and frames[index].due <= elapsed:
            frame = frames[index]
            frame.sent = time.perf_counter_ns()
            item = (frame.data, wall_ms(), frame.connector.epoch)
            try:
                frame.connector.raw.put_nowait(item)
            except asyncio.QueueFull:
                await frame.connector.raw.put(item)
            index += 1
        if index < count:
            await asyncio.sleep(max(0.0, frames[index].due - (time.perf_counter() - started)))
    for _ in range(2000):
        busy = any(not c.raw.empty() for c in service.pool.connectors()) or service.input.items
        if not busy and not service.distributor.items and not service.distributor.flight:
            break
        await asyncio.sleep(0.005)
    if profiler is not None:
        profiler.disable()
    cpu = time.process_time() - cpu
    wall = time.perf_counter() - wall
    gc_runs = gc.get_stats()[0]["collections"] - gc_before
    lag = service.loop_lag()
    rss_after = process.memory_info().rss
    traced_after = tracemalloc.get_traced_memory() if tracing else (0, 0)
    snapshot = tracemalloc.take_snapshot() if tracing else None
    counters = vars(hub.counters).copy()
    candles = hub.engine.builder.stats.candles
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await service.pool.stop()
    if child is not None:
        await nc.close()
        received = parent_end.recv() if parent_end.poll(30) else []
        child.join(5)
    else:
        received = nc.collect()
    service.archive.close()

    sent: dict[tuple, deque[int]] = defaultdict(deque)
    for frame in frames:
        for key in frame.keys:
            sent[key].append(frame.sent)
    latencies = []
    worst: list[tuple[float, float]] = []
    origin_ns = int(started * 1e9)
    for key, at in received:
        found = sent.get(key)
        if found:
            stamp = found.popleft()
            latency = (at - stamp) / 1e6
            latencies.append(latency)
            worst.append((latency, (stamp - origin_ns) / 1e9))
    latencies.sort()
    worst.sort(reverse=True)
    slowest: dict[int, float] = {}
    for latency, at in worst:
        slowest.setdefault(int(at), round(latency, 1))
        if len(slowest) >= 8:
            break
    result = {
        "instruments": len(items),
        "seconds": round(wall, 2),
        "frames": count,
        "ticks_in": expected,
        "ticks_out": len(received),
        "matched": len(latencies),
        "cpu_s": round(cpu, 3),
        "cpu_pct_of_core": round(100 * cpu / wall, 1),
        "cpu_ms_per_1000_ticks": round(1000 * cpu * 1000 / max(expected, 1), 2),
        "latency_ms": {
            "p50": round(percentile(latencies, 0.50), 3),
            "p95": round(percentile(latencies, 0.95), 3),
            "p99": round(percentile(latencies, 0.99), 3),
            "max": round(latencies[-1], 3) if latencies else 0.0,
        },
        "slowest_by_second": slowest,
        "loop_lag_ms": lag,
        "gc_gen0_per_1000_ticks": round(1000 * gc_runs / max(expected, 1), 2),
        "rss_mb": {
            "before_plan": round(rss_before / 2**20, 1),
            "after_plan": round(rss_loaded / 2**20, 1),
            "after_run": round(rss_after / 2**20, 1),
        },
        "candles_closed": candles,
        "counters": {k: v for k, v in counters.items() if v},
    }
    if tracing:
        result["traced_kb"] = {
            "plan_per_instrument_bytes": round((traced_loaded - traced_before) / max(len(items), 1)),
            "after_run": round(traced_after[0] / 1024),
            "peak": round(traced_after[1] / 1024),
        }
        top = snapshot.statistics("lineno")[: args.top]
        result["top_allocations"] = [f"{s.size / 1024:.0f} KiB {s.count} {s.traceback[0]}" for s in top]
    if profiler is not None:
        stats = pstats.Stats(profiler)
        stats.sort_stats(args.cprofile)
        stats.print_stats(args.top)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m market_data.stream.tools.load")
    parser.add_argument("--seconds", type=float, default=75.0)
    parser.add_argument("--rate", type=float, default=1900.0)
    parser.add_argument("--instruments", type=int, default=8060)
    parser.add_argument("--kite-frames", type=float, default=10.0)
    parser.add_argument("--nubra-frames", type=float, default=20.0)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--backups", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--nats", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--files", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--uvloop", action=argparse.BooleanOptionalAction, default=uvloop is not None)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--cprofile", choices=("tottime", "cumulative"), default=None)
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--json", default=None)
    args = parser.parse_args()
    sys.setswitchinterval(SWITCH_INTERVAL)
    if args.uvloop:
        result = uvloop.run(run(args))
    else:
        result = asyncio.run(run(args))
    text = json.dumps(result, indent=1)
    print(text)
    if args.json:
        with open(args.json, "w") as handle:
            handle.write(text)


if __name__ == "__main__":
    main()
