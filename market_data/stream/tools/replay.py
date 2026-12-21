from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

from core.marketdata import codec
from core.marketdata.ticks import Candle, Tick, paise
from core.scheduling.market_calendar import IST, Calendar

from ..candles.builder import CandleBuilder, Result
from ..candles.clock import MINUTE, SessionClock, ist_date, minute_of
from ..candles.engine import CandleEngine
from ..candles.rules import exchange_of
from ..config.candles import parse_close_rules
from ..database.tickfile import ArchivedBatch, ArchivedEvent, frames_of, read_records

FIELDS = ("open", "high", "low", "close", "volume", "oi", "ticks")
PROBE_GRACE_MS = 2000


@dataclass
class Replay:
    candles: list[Candle]
    engine: CandleEngine
    late: list[tuple[str, int, int]] = field(default_factory=list)
    ticks: int = 0
    frames: int = 0
    tick_bytes: int = 0
    candle_bytes: int = 0
    exchange_minutes: Counter = field(default_factory=Counter)
    finals: list[tuple[str, int, int]] = field(default_factory=list)
    amended: int = 0
    amended_by: Counter = field(default_factory=Counter)
    restarts: int = 0

    @property
    def minutes(self) -> int:
        return len({minute for _, minute, _ in self.finals})

    @property
    def builder(self) -> CandleBuilder:
        return self.engine.builder


def batches(ticks) -> Iterator[ArchivedBatch]:
    return frames_of(ticks)


def frames(path: Path | str) -> Iterator[ArchivedBatch | ArchivedEvent]:
    return read_records(path)


def replay(
    records: Iterable[ArchivedBatch | ArchivedEvent],
    sessions: SessionClock,
    clock_ms: dict[str, int | None] | None = None,
) -> Replay:
    late: list[tuple[str, int, int]] = []

    def on_late(tick: Tick, minute: int) -> None:
        late.append((tick.key, minute, tick.volume or 0))

    out = Replay([], CandleEngine(sessions, on_late=on_late, clock_ms=clock_ms), late)
    engine = out.engine
    started = False
    wake: int | None = None
    last = 0
    index: dict[tuple[str, int], int] = {}

    def collect(result: Result, now: int) -> None:
        for exchange, minute, _candles, _expected in result.exchange_minutes:
            out.exchange_minutes[exchange] += 1
            out.finals.append((exchange, minute, now - minute - MINUTE))
        for candle in result.closed:
            payload = codec.encode_candle(candle)
            out.candle_bytes += len(payload)
            index[(candle.key, candle.minute)] = len(out.candles)
            out.candles.extend(codec.decode_candles(payload))
        for candle in result.amended.values():
            out.amended += 1
            out.amended_by[exchange_of(candle.key)] += 1
            (copy,) = codec.decode_candles(codec.encode_candle(candle))
            found = index.get((candle.key, candle.minute))
            if found is None:
                index[(candle.key, candle.minute)] = len(out.candles)
                out.candles.append(copy)
            else:
                out.candles[found] = copy

    def catch_up(now: int) -> None:
        nonlocal wake
        if wake is None:
            wake = engine.next_wake(now)
        while wake <= now:
            collect(engine.advance(wake), wake)
            wake = engine.next_wake(wake)

    for record in records:
        if isinstance(record, ArchivedEvent):
            now = record.hub_ms
            if record.name == "start":
                if started:
                    out.restarts += 1
                watermark = engine.watermark
                engine = out.engine = CandleEngine(
                    sessions, record.data.get("segments") or (), on_late=on_late, clock_ms=clock_ms
                )
                engine.start(now, max(watermark, int(record.data.get("floor", 0)) - MINUTE))
                started = True
                wake = None
            elif not started:
                continue
            elif record.name == "stop":
                catch_up(now)
                collect(engine.stop(now), now)
                started = False
            elif record.name == "switch":
                catch_up(now)
                for key in record.data.get("keys", ()):
                    collect(engine.switch(key, str(record.data.get("connection") or ""), now), now)
            elif record.name == "clear_oi":
                engine.builder.clear_oi()
            elif record.name == "reload":
                catch_up(now)
                engine.set_segments(record.data.get("segments") or ())
                for key in record.data.get("removed", ()):
                    collect(engine.switch(key, "", now), now)
            continue
        now = record.hub_ms
        if not started:
            engine.start(now)
            started = True
        catch_up(now)
        ticks = record.ticks
        out.tick_bytes += codec.HEADER.size + len(ticks) * codec.TICK.size
        out.frames += 1
        out.ticks += len(ticks)
        if ticks:
            last = max(last, ticks[-1].recv_ts, now)
        result = engine.ingest(record.connection, record.epoch, ticks, now)
        collect(result, now)
        if result.deadline and result.deadline < wake:
            wake = engine.next_wake(now)
    if started:
        result = engine.builder.advance(minute_of(last) + MINUTE)
        engine.builder.flush(result)
        collect(result, last)
    return out


def probe(records: Iterable[ArchivedBatch | ArchivedEvent], session) -> dict[tuple[str, int], dict]:
    state: dict[str, dict] = {}
    bars: dict[tuple[str, int], dict] = {}

    def finalize(key: str, s: dict) -> None:
        bar = s.pop("bar")
        bars[(key, bar["minute"])] = {
            "open": bar["o"],
            "high": bar["h"],
            "low": bar["l"],
            "close": bar["c"],
            "volume": bar["vol_end"] - bar["vol_prev"],
            "oi": bar["oi"],
            "ticks": bar["n"],
        }

    for record in records:
        if not isinstance(record, ArchivedBatch) or not record.ticks:
            continue
        frame = record.ticks
        now = frame[0].recv_ts
        cutoff = (now - PROBE_GRACE_MS) // MINUTE * MINUTE
        for key, s in state.items():
            if s.get("bar") and s["bar"]["minute"] < cutoff:
                finalize(key, s)
        for t in frame:
            s = state.setdefault(t.key, {"last_vol": None})
            ts = t.ts or t.recv_ts
            if not session(ts):
                continue
            traded = t.volume is not None and s["last_vol"] is not None and t.volume > s["last_vol"]
            minute = minute_of(ts)
            bar = s.get("bar")
            if bar and minute > bar["minute"]:
                finalize(t.key, s)
                bar = None
            if bar and minute < bar["minute"]:
                pass
            elif traded:
                if bar is None:
                    bar = s["bar"] = {
                        "minute": minute,
                        "o": t.ltp,
                        "h": t.ltp,
                        "l": t.ltp,
                        "c": t.ltp,
                        "vol_prev": s["last_vol"],
                        "n": 0,
                        "oi": None,
                        "vol_end": t.volume,
                    }
                bar["h"] = max(bar["h"], t.ltp)
                bar["l"] = min(bar["l"], t.ltp)
                bar["c"] = t.ltp
                bar["vol_end"] = t.volume
                bar["n"] += 1
            if bar and t.oi is not None:
                bar["oi"] = t.oi
            if t.volume is not None:
                s["last_vol"] = t.volume
    for key, s in state.items():
        if s.get("bar"):
            finalize(key, s)
    return bars


def load_recorded(path: Path) -> dict[tuple[str, int], dict]:
    out = {}
    with open(path) as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            out[(row["key"], row["minute"])] = {
                "open": paise(row["open"]),
                "high": paise(row["high"]),
                "low": paise(row["low"]),
                "close": paise(row["close"]),
                "volume": row["volume"],
                "oi": row["oi"],
                "ticks": row["ticks"],
            }
    return out


def as_row(candle: Candle) -> dict:
    return {name: getattr(candle, name) for name in FIELDS}


def explain(
    new: dict[tuple[str, int], dict],
    recorded: dict[tuple[str, int], dict],
    late: list[tuple[str, int, int]],
) -> dict:
    late_minutes: dict[str, set[int]] = defaultdict(set)
    carried: dict[str, set[int]] = defaultdict(set)
    new_minutes: dict[str, list[int]] = defaultdict(list)
    for key, minute in sorted(new):
        new_minutes[key].append(minute)
    for key, minute, _volume in late:
        late_minutes[key].add(minute)
        following = [m for m in new_minutes[key] if m > minute]
        if following:
            carried[key].add(following[0])
    kinds = Counter()
    causes = Counter()
    fields = Counter()
    examples: dict[str, list] = defaultdict(list)
    for item in sorted(set(new) | set(recorded)):
        a, b = new.get(item), recorded.get(item)
        if a == b:
            continue
        key, minute = item
        kind = "only_new" if b is None else "only_recorded" if a is None else "different"
        kinds[kind] += 1
        changed = set()
        if a and b:
            changed = {name for name in FIELDS if a[name] != b[name]}
            for name in changed:
                fields[name] += 1
        found = set()
        if changed == {"oi"}:
            found.add("probe_oi_window")
        if minute in late_minutes[key]:
            found.add("late_dropped")
        if minute in carried[key]:
            found.add("late_volume_carried")
        if not found:
            found.add("probe_grace_timing")
        label = "+".join(sorted(found))
        causes[label] += 1
        if len(examples[label]) < 3:
            when = datetime.fromtimestamp(minute / 1000, IST).strftime("%H:%M")
            examples[label].append({"key": key, "minute": when, "kind": kind, "new": a, "recorded": b})
    return {
        "kinds": dict(kinds),
        "fields": dict(fields),
        "causes": dict(causes.most_common()),
        "examples": examples,
    }


def percentile(values: list[int], share: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def close_report(run: Replay) -> dict:
    by_exchange: dict[str, list[int]] = defaultdict(list)
    for exchange, _minute, after in run.finals:
        by_exchange[exchange].append(after)
    late = Counter(exchange_of(key) for key, _minute, _volume in run.late)
    return {
        exchange: {
            "minutes": len(values),
            "final_ms": {
                "p50": percentile(values, 0.5),
                "p95": percentile(values, 0.95),
                "max": max(values),
            },
            "amended_candles": run.amended_by[exchange],
            "late_trades": late[exchange],
        }
        for exchange, values in sorted(by_exchange.items())
    }


def compare(
    ticks_path: Path,
    candles_path: Path | None,
    calendar: Calendar | None = None,
    clock_ms: dict[str, int | None] | None = None,
) -> dict:
    sessions = SessionClock(calendar)
    run = replay(frames(ticks_path), sessions, clock_ms)
    stats = run.builder.stats
    report = {
        "ticks": run.ticks,
        "frames": run.frames,
        "tick_bytes_per_tick": round(run.tick_bytes / max(run.ticks, 1), 1),
        "trades": stats.trades,
        "baselines": stats.baselines,
        "late_trades": stats.late,
        "amended_trades": stats.amended,
        "out_of_session_trades": stats.out_of_session,
        "candles": len(run.candles),
        "candle_bytes": round(run.candle_bytes / max(len(run.candles), 1), 1),
        "closes": close_report(run),
    }
    if candles_path is None:
        return report
    first = next(r for r in frames(ticks_path) if isinstance(r, ArchivedBatch) and r.ticks).ticks[0].recv_ts
    day = ist_date(first)
    end = int(datetime.combine(day, time(23, 55), IST).timestamp() * 1000)
    start = int(datetime.combine(day, time(9, 0), IST).timestamp() * 1000)

    def probe_session(ms: int) -> bool:
        return start <= ms < end

    recorded = load_recorded(candles_path)
    ported = probe(frames(ticks_path), probe_session)
    new = {(c.key, c.minute): as_row(c) for c in run.candles}
    same = sum(1 for k, v in new.items() if recorded.get(k) == v)
    report.update(
        recorded=len(recorded),
        identical=same,
        probe_port_reproduces=sum(1 for k, v in ported.items() if recorded.get(k) == v),
        probe_port_candles=len(ported),
        new_volume=sum(v["volume"] for v in new.values()),
        recorded_volume=sum(v["volume"] for v in recorded.values()),
        differences=explain(new, recorded, run.late),
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m market_data.stream.tools.replay")
    parser.add_argument("ticks", type=Path)
    parser.add_argument("--candles", type=Path)
    parser.add_argument("--calendar", type=Path)
    parser.add_argument("--close", default=None)
    args = parser.parse_args()
    calendar = None
    if args.calendar:
        calendar = Calendar.from_snapshot(json.loads(args.calendar.read_text()))
    clock_ms = parse_close_rules(args.close) if args.close is not None else None
    print(json.dumps(compare(args.ticks, args.candles, calendar, clock_ms), indent=1, default=str))


if __name__ == "__main__":
    main()
