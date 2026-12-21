from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

from core.scheduling.market_calendar import IST

from .codec import decode_candles, decode_greeks, encode_candle
from .ticks import SEGMENT_EXCHANGE, Candle, GreekRow

DEFAULT_REDIS_URL = "redis://redis:6379/0"
BAR_PREFIX = "md:bar:"
GREEKS_PREFIX = "md:greeks:"
GREEKS_MARKER = "md:greeks:last"
GREEKS_EXCHANGE_MARKER = "md:greeks:marker:{exchange}"
STRADDLE_PREFIX = "md:straddle:"
MINUTE_MARK = "md:minute:last"
KEEP_UNTIL = time(8, 0)
KEEP_DAYS = 2
MARK_TTL = 24 * 3600
SCRIPT_BATCH = 2000
TRIM_BATCH = 1000
REPLACE_SCRIPT = """
local minute = ARGV[1]
local at = ARGV[2]
for i = 1, #KEYS do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], minute, minute)
  redis.call('ZADD', KEYS[i], minute, ARGV[i + 2])
  redis.call('EXPIREAT', KEYS[i], at)
end
return #KEYS
"""


def redis_url() -> str | None:
    url = os.environ.get("REDIS_URL", DEFAULT_REDIS_URL).strip()
    return url or None


def connect(url: str | None = None):
    import redis.asyncio as redis

    from core.security import credentials

    return redis.Redis.from_url(
        url or redis_url(), socket_timeout=5, socket_connect_timeout=5, **credentials.redis_options()
    )


def bar_key(day: date, key: str) -> str:
    return f"{BAR_PREFIX}{day.isoformat()}:{key}"


def candle_day(minute: int) -> date:
    return datetime.fromtimestamp(minute / 1000, IST).date()


def expires_at(day: date) -> int:
    return int(datetime.combine(day + timedelta(days=KEEP_DAYS), KEEP_UNTIL, IST).timestamp())


async def write(redis, bars: Iterable[tuple[Candle, bytes]], minute: int | None = None) -> int:
    pipe = redis.pipeline(transaction=False)
    count = 0
    expiring: dict[str, int] = {}
    for candle, payload in bars:
        day = candle_day(candle.minute)
        name = bar_key(day, candle.key)
        pipe.zremrangebyscore(name, candle.minute, candle.minute)
        pipe.zadd(name, {payload: candle.minute})
        expiring[name] = expires_at(day)
        count += 1
    for name, at in expiring.items():
        pipe.expireat(name, at)
    if minute is not None:
        pipe.set(MINUTE_MARK, minute, ex=MARK_TTL)
        count += 1
    if count:
        await pipe.execute()
    return count


WRITE_SCRIPT = """
local bars = tonumber(ARGV[1])
local ttl = ARGV[2]
local n = 3
for i = 1, bars do
  local score = ARGV[n]
  redis.call('ZREMRANGEBYSCORE', KEYS[i], score, score)
  redis.call('ZADD', KEYS[i], score, ARGV[n + 1])
  redis.call('EXPIREAT', KEYS[i], ARGV[n + 2])
  n = n + 3
end
if #KEYS > bars then
  redis.call('SET', KEYS[#KEYS], ARGV[n], 'EX', ttl)
end
return bars
"""


WRITE_SHA = hashlib.sha1(WRITE_SCRIPT.encode()).hexdigest()


async def run_script(redis, script: str, sha: str, numkeys: int, *args) -> object:
    evalsha = getattr(redis, "evalsha", None)
    if evalsha is None:
        return await redis.eval(script, numkeys, *args)
    from redis.exceptions import NoScriptError

    try:
        return await evalsha(sha, numkeys, *args)
    except NoScriptError:
        return await redis.eval(script, numkeys, *args)


async def write_chunks(redis, bars: list[tuple[Candle, bytes]], minute: int | None = None) -> int:
    if len(bars) <= SCRIPT_BATCH:
        return await write_batch(redis, bars, minute)
    chunks = [bars[start : start + SCRIPT_BATCH] for start in range(0, len(bars), SCRIPT_BATCH)]
    results = await asyncio.gather(*(write_batch(redis, chunk) for chunk in chunks), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    written = sum(results)
    if minute is not None:
        written += await write_batch(redis, [], minute)
    return written


async def write_batch(redis, bars: Iterable[tuple[Candle, bytes]], minute: int | None = None) -> int:
    keys: list[str] = []
    values: list = []
    days: dict[int, tuple[str, int]] = {}
    for candle, payload in bars:
        start = candle.minute
        found = days.get(start)
        if found is None:
            day = candle_day(start)
            found = days[start] = (f"{BAR_PREFIX}{day.isoformat()}:", expires_at(day))
        keys.append(found[0] + candle.key)
        values += (start, payload, found[1])
    count = len(keys)
    if minute is not None:
        keys.append(MINUTE_MARK)
        values.append(minute)
    if not keys:
        return 0
    await run_script(redis, WRITE_SCRIPT, WRITE_SHA, len(keys), *keys, count, MARK_TTL, *values)
    return len(keys)


async def minute_mark(redis) -> int | None:
    value = await redis.get(MINUTE_MARK)
    return int(value) if value else None


async def write_candles(redis, candles: Iterable[Candle]) -> int:
    return await write(redis, [(c, encode_candle(c)) for c in candles])


async def closed(redis, key: str, day: date, limit: int = 10) -> list[Candle]:
    rows = await redis.zrevrange(bar_key(day, key), 0, max(limit, 1) - 1)
    return [decode_candles(row)[0] for row in rows]


async def latest(redis, key: str, day: date) -> Candle | None:
    found = await closed(redis, key, day, 1)
    return found[0] if found else None


async def day_keys(redis, day: date) -> list[str]:
    prefix = f"{BAR_PREFIX}{day.isoformat()}:"
    out = []
    async for name in redis.scan_iter(match=f"{prefix}*", count=1000):
        text = name.decode() if isinstance(name, bytes) else name
        out.append(text[len(prefix) :])
    return sorted(out)


async def day_candles(redis, day: date, keys: list[str]) -> list[Candle]:
    pipe = redis.pipeline(transaction=False)
    for key in keys:
        pipe.zrange(bar_key(day, key), 0, -1)
    out: list[Candle] = []
    for rows in await pipe.execute():
        out.extend(decode_candles(row)[0] for row in rows)
    return out


def greeks_key(day: date, key: str) -> str:
    return f"{GREEKS_PREFIX}{day.isoformat()}:{key}"


def _replace(pipe, minute: int, at: int, names: list[str], members: list[bytes | str]) -> None:
    for start in range(0, len(names), SCRIPT_BATCH):
        keys = names[start : start + SCRIPT_BATCH]
        pipe.eval(REPLACE_SCRIPT, len(keys), *keys, minute, at, *members[start : start + SCRIPT_BATCH])


def _greek_items(day: date, items: Iterable[tuple[str, bytes]]) -> tuple[list[str], list[bytes]]:
    names, members = [], []
    prefix = f"{GREEKS_PREFIX}{day.isoformat()}:"
    for key, payload in items:
        names.append(prefix + key)
        members.append(payload)
    return names, members


def _straddle_items(day: date, rows: Iterable) -> tuple[list[str], list[str]]:
    import json

    names, members = [], []
    for row in rows:
        names.append(straddle_key(day, row.segment, row.name, row.expiry))
        members.append(json.dumps(row.to_dict(), separators=(",", ":")))
    return names, members


async def write_minute(
    redis,
    minute: int,
    greeks: Iterable[tuple[str, bytes]] = (),
    straddles: Iterable = (),
    markers: dict[str | None, int] | None = None,
) -> int:
    day = candle_day(minute)
    at = expires_at(day)
    names, members = _greek_items(day, greeks)
    straddle_names, straddle_members = _straddle_items(day, straddles)
    if names or straddle_names:
        pipe = redis.pipeline(transaction=False)
        _replace(pipe, minute, at, names, members)
        _replace(pipe, minute, at, straddle_names, straddle_members)
        for result in await pipe.execute():
            if isinstance(result, BaseException):
                raise result
    if markers:
        await write_greeks_markers(redis, markers)
    return len(names)


async def write_greeks(redis, minute: int, items: Iterable[tuple[str, bytes]], marker: bool = True) -> int:
    items = list(items)
    if not items:
        return 0
    return await write_minute(redis, minute, items, markers={None: minute} if marker else None)


def greeks_marker_key(exchange: str | None = None) -> str:
    return GREEKS_EXCHANGE_MARKER.format(exchange=exchange) if exchange else GREEKS_MARKER


async def write_greeks_markers(redis, markers: dict[str | None, int]) -> None:
    if not markers:
        return
    pipe = redis.pipeline(transaction=False)
    for exchange, minute in markers.items():
        pipe.set(greeks_marker_key(exchange), minute, ex=MARK_TTL)
    await pipe.execute()


async def greeks(
    redis, key: str, day: date, start: int | None = None, end: int | None = None, limit: int = 375
) -> list[GreekRow]:
    rows = await redis.zrevrangebyscore(
        greeks_key(day, key),
        "+inf" if end is None else end,
        "-inf" if start is None else start,
        start=0,
        num=max(limit, 1),
    )
    return [decode_greeks(row)[0] for row in rows]


async def greeks_marker(redis, exchange: str | None = None) -> int | None:
    value = await redis.get(greeks_marker_key(exchange))
    return int(value) if value else None


async def greek_day_keys(redis, day: date) -> list[str]:
    prefix = f"{GREEKS_PREFIX}{day.isoformat()}:"
    out = []
    async for name in redis.scan_iter(match=f"{prefix}*", count=1000):
        text = name.decode() if isinstance(name, bytes) else name
        out.append(text[len(prefix) :])
    return sorted(out)


async def day_greeks(redis, day: date, keys: list[str]) -> list[GreekRow]:
    pipe = redis.pipeline(transaction=False)
    for key in keys:
        pipe.zrange(greeks_key(day, key), 0, -1)
    out: list[GreekRow] = []
    for rows in await pipe.execute():
        out.extend(decode_greeks(row)[0] for row in rows)
    return out


async def day_candle_payloads(redis, day: date, keys: list[str]) -> list[bytes]:
    pipe = redis.pipeline(transaction=False)
    for key in keys:
        pipe.zrange(bar_key(day, key), 0, -1)
    return [row for rows in await pipe.execute() for row in rows]


def straddle_key(day: date, segment: str, name: str, expiry: date) -> str:
    return f"{STRADDLE_PREFIX}{day.isoformat()}:{segment}:{name}:{expiry.isoformat()}"


async def day_straddles(redis, day: date) -> list[tuple[str, str, date, str]]:
    prefix = f"{STRADDLE_PREFIX}{day.isoformat()}:"
    out = []
    async for raw in redis.scan_iter(match=f"{prefix}*", count=1000):
        text = raw.decode() if isinstance(raw, bytes) else raw
        segment, _, rest = text[len(prefix) :].partition(":")
        name, _, expiry = rest.rpartition(":")
        try:
            out.append((segment, name, date.fromisoformat(expiry), text))
        except ValueError:
            continue
    return sorted(out)


def traded(candle: Candle) -> bool:
    if candle.backfilled or candle.volume > 0:
        return True
    return candle.key.split(":", 1)[0].endswith("_INDEX") and candle.ticks > 0


def _first_traded(batches: list[list[bytes]]) -> list[int | None]:
    return [next((c.minute for row in rows for c in decode_candles(row) if traded(c)), None) for rows in batches]


async def last_traded(redis, names: Iterable[str], step: int = 64) -> list[int | None]:
    import asyncio

    names = list(names)
    found: list[int | None] = [None] * len(names)
    todo = list(range(len(names)))
    start = 0
    while todo:
        stop = start + step - 1
        left = []
        for at in range(0, len(todo), TRIM_BATCH):
            batch = todo[at : at + TRIM_BATCH]
            pipe = redis.pipeline(transaction=False)
            for index in batch:
                pipe.zrevrange(names[index], start, stop)
            rows = [list(r or ()) for r in await pipe.execute()]
            for index, got, hit in zip(batch, rows, await asyncio.to_thread(_first_traded, rows), strict=True):
                if hit is not None:
                    found[index] = hit
                elif len(got) == step:
                    left.append(index)
        todo, start, step = left, stop + 1, step * 4
    return found


def _traded_minutes(batches: list[list[bytes]]) -> list[set[int]]:
    return [{c.minute for row in rows for c in decode_candles(row) if traded(c)} for rows in batches]


async def traded_minutes(redis, names: Iterable[str]) -> list[set[int]]:
    names = list(names)
    out: list[set[int]] = []
    for start in range(0, len(names), TRIM_BATCH):
        pipe = redis.pipeline(transaction=False)
        for name in names[start : start + TRIM_BATCH]:
            pipe.zrange(name, 0, -1)
        rows = [list(r or ()) for r in await pipe.execute()]
        out += await asyncio.to_thread(_traded_minutes, rows)
    return out


async def last_scores(redis, names: Iterable[str]) -> list[int | None]:
    names = list(names)
    out: list[int | None] = []
    for start in range(0, len(names), TRIM_BATCH):
        pipe = redis.pipeline(transaction=False)
        for name in names[start : start + TRIM_BATCH]:
            pipe.zrange(name, -1, -1, withscores=True)
        out += [int(rows[0][1]) if rows else None for rows in await pipe.execute()]
    return out


async def sizes(redis, names: Iterable[str]) -> list[int]:
    names = list(names)
    out: list[int] = []
    for start in range(0, len(names), TRIM_BATCH):
        pipe = redis.pipeline(transaction=False)
        for name in names[start : start + TRIM_BATCH]:
            pipe.zcard(name)
        out += [int(n or 0) for n in await pipe.execute()]
    return out


async def trim(redis, names: Iterable[str], keep_first: bool = False) -> int:
    names = list(names)
    removed = 0
    for start in range(0, len(names), TRIM_BATCH):
        pipe = redis.pipeline(transaction=False)
        for name in names[start : start + TRIM_BATCH]:
            pipe.zremrangebyrank(name, 1 if keep_first else 0, -2)
        removed += sum(int(n or 0) for n in await pipe.execute())
    return removed


async def write_straddles(redis, minute: int, rows: Iterable) -> int:
    rows = list(rows)
    if rows:
        await write_minute(redis, minute, straddles=rows)
    return len(rows)


async def straddles(
    redis,
    segment: str,
    name: str,
    expiry: date,
    day: date,
    start: int | None = None,
    end: int | None = None,
    limit: int = 2000,
) -> list[dict]:
    import json

    rows = await redis.zrevrangebyscore(
        straddle_key(day, segment, name, expiry),
        "+inf" if end is None else end,
        "-inf" if start is None else start,
        start=0,
        num=max(limit, 1),
    )
    return [json.loads(row) for row in rows[::-1]]


BACKFILL_SCRIPT = """
local first = tonumber(ARGV[1])
local from = tonumber(ARGV[2])
local stop = tonumber(ARGV[3])
local held = {}
local after = {}
for i = 5, #ARGV, 2 do
  local score = tonumber(ARGV[i])
  if score < from then
    held[i] = redis.call('ZCOUNT', KEYS[1], ARGV[i], ARGV[i]) > 0
    local before = score - 60000
    after[i] = held[i] and before >= first and redis.call('ZCOUNT', KEYS[1], before, before) == 0
  end
end
local filled = 0
local replaced = 0
for i = 5, #ARGV, 2 do
  local score = tonumber(ARGV[i])
  if score < stop then
    if score >= from or after[i] then
      redis.call('ZREMRANGEBYSCORE', KEYS[1], ARGV[i], ARGV[i])
      redis.call('ZADD', KEYS[1], ARGV[i], ARGV[i + 1])
      replaced = replaced + 1
    elseif not held[i] then
      redis.call('ZADD', KEYS[1], ARGV[i], ARGV[i + 1])
      filled = filled + 1
    end
  end
end
if filled + replaced > 0 then
  redis.call('EXPIREAT', KEYS[1], ARGV[4])
end
return {filled, replaced}
"""
BACKFILL_SHA = hashlib.sha1(BACKFILL_SCRIPT.encode()).hexdigest()
REDO_PREFIX = "md:greeks:redo:"
PENDING_PREFIX = "md:backfill:pending:"
FIRST_PREFIX = "md:backfill:first:"
SETTLED_PREFIX = "md:backfill:settled:"
FAILED_SUFFIX = ":failed"


async def backfill(
    redis, key: str, candles: Iterable[Candle], first: int, replace_from: int, until: int
) -> tuple[int, int]:
    by_day: dict[date, list] = {}
    for candle in candles:
        if candle.minute < until:
            by_day.setdefault(candle_day(candle.minute), []).extend((candle.minute, encode_candle(candle)))
    filled = replaced = 0
    for day, values in by_day.items():
        for start in range(0, len(values), 2 * SCRIPT_BATCH):
            found = await run_script(
                redis,
                BACKFILL_SCRIPT,
                BACKFILL_SHA,
                1,
                bar_key(day, key),
                first,
                replace_from,
                until,
                expires_at(day),
                *values[start : start + 2 * SCRIPT_BATCH],
            )
            filled += int(found[0])
            replaced += int(found[1])
    return filled, replaced


def redo_key(day: date) -> str:
    return f"{REDO_PREFIX}{day.isoformat()}"


async def add_greeks_redo(redis, day: date, windows: Iterable[tuple[str, int, int]]) -> int:
    members = {f"{exchange}:{start}:{end}": start for exchange, start, end in windows if end > start}
    if not members:
        return 0
    pipe = redis.pipeline(transaction=False)
    pipe.zadd(redo_key(day), members)
    pipe.expireat(redo_key(day), expires_at(day))
    await pipe.execute()
    return len(members)


async def greeks_redo(redis, day: date) -> list[tuple[str, str, int, int]]:
    out = []
    for raw in await redis.zrange(redo_key(day), 0, -1):
        member = raw.decode() if isinstance(raw, bytes) else str(raw)
        exchange, _, rest = member.partition(":")
        start, _, end = rest.partition(":")
        try:
            out.append((member, exchange, int(start), int(end)))
        except ValueError:
            continue
    return out


async def clear_greeks_redo(redis, day: date, members: Iterable[str]) -> None:
    members = list(members)
    if members:
        await redis.zrem(redo_key(day), *members)


def pending_key(day: date) -> str:
    return f"{PENDING_PREFIX}{day.isoformat()}"


def left_key(day: date, field: str) -> str:
    return f"{PENDING_PREFIX}{day.isoformat()}:{field}"


def first_key(day: date) -> str:
    return f"{FIRST_PREFIX}{day.isoformat()}"


def backfill_failed_key(day: date, field: str) -> str:
    return f"{left_key(day, field)}{FAILED_SUFFIX}"


def settled_key(day: date) -> str:
    return f"{SETTLED_PREFIX}{day.isoformat()}"


def backfill_exchanges(keys: Iterable[str]) -> list[str]:
    return sorted({SEGMENT_EXCHANGE.get(key.partition(":")[0], "") for key in keys} - {""})


def pending_entry(exchanges: list[str], keys: int, until: int, asked_ms: int, tracked: bool = False) -> str:
    entry = {"exchanges": exchanges, "keys": keys, "until": until, "asked": asked_ms}
    if tracked:
        entry["tracked"] = True
    return json.dumps(entry)


MARK_BACKFILL_SCRIPT = """
local field, value, at, batch = ARGV[1], ARGV[2], ARGV[3], tonumber(ARGV[4])
if redis.call('SISMEMBER', KEYS[1], field) == 1 then
  return 0
end
redis.call('DEL', KEYS[3], KEYS[4])
for i = 5, #ARGV, batch do
  redis.call('SADD', KEYS[3], unpack(ARGV, i, math.min(i + batch - 1, #ARGV)))
end
redis.call('EXPIREAT', KEYS[3], at)
redis.call('HSET', KEYS[2], field, value)
redis.call('EXPIREAT', KEYS[2], at)
return 1
"""
MARK_BACKFILL_SHA = hashlib.sha1(MARK_BACKFILL_SCRIPT.encode()).hexdigest()

CLEAR_BACKFILL_SCRIPT = """
local field, at, outcome = ARGV[1], ARGV[2], ARGV[3]
if outcome == 'failed' then
  redis.call('SUNIONSTORE', KEYS[4], KEYS[4], KEYS[3])
  redis.call('EXPIREAT', KEYS[4], at)
elseif outcome == 'reset' then
  redis.call('DEL', KEYS[4])
end
redis.call('SADD', KEYS[1], field)
redis.call('EXPIREAT', KEYS[1], at)
redis.call('HDEL', KEYS[2], field)
redis.call('DEL', KEYS[3])
return 1
"""
CLEAR_BACKFILL_SHA = hashlib.sha1(CLEAR_BACKFILL_SCRIPT.encode()).hexdigest()


def _backfill_keys(day: date, field: str) -> tuple[str, str, str, str]:
    return settled_key(day), pending_key(day), left_key(day, field), backfill_failed_key(day, field)


async def mark_backfill(redis, day: date, field: str, value: str, keys: Iterable[str] = ()) -> bool:
    marked = await run_script(
        redis,
        MARK_BACKFILL_SCRIPT,
        MARK_BACKFILL_SHA,
        4,
        *_backfill_keys(day, field),
        field,
        value,
        expires_at(day),
        SCRIPT_BATCH,
        *dict.fromkeys(keys),
    )
    return bool(marked)


async def backfill_done(redis, day: date, fields: Iterable[str], key: str) -> None:
    fields = list(fields)
    if not fields:
        return
    pipe = redis.pipeline(transaction=False)
    for field in fields:
        pipe.srem(left_key(day, field), key)
    await pipe.execute()


async def backfill_skipped(redis, day: date, field: str, keys: Iterable[str]) -> None:
    keys = list(keys)
    for start in range(0, len(keys), SCRIPT_BATCH):
        await redis.srem(left_key(day, field), *keys[start : start + SCRIPT_BATCH])


async def backfill_failed(redis, day: date, fields: Iterable[str], key: str) -> None:
    fields = list(fields)
    if not fields:
        return
    at = expires_at(day)
    pipe = redis.pipeline(transaction=True)
    for field in fields:
        failed = backfill_failed_key(day, field)
        pipe.sadd(failed, key)
        pipe.expireat(failed, at)
        pipe.srem(left_key(day, field), key)
    await pipe.execute()


async def backfill_failures(redis, day: date, field: str) -> set[str]:
    return {
        raw.decode() if isinstance(raw, bytes) else str(raw)
        for raw in await redis.smembers(backfill_failed_key(day, field))
    }


async def clear_backfill(
    redis, day: date, field: str, failures: bool = False, *, fail_pending: bool = False
) -> None:
    await run_script(
        redis,
        CLEAR_BACKFILL_SCRIPT,
        CLEAR_BACKFILL_SHA,
        4,
        *_backfill_keys(day, field),
        field,
        expires_at(day),
        "failed" if fail_pending else "reset" if failures else "done",
    )


async def backfill_first(redis, day: date) -> set[str]:
    return {raw.decode() if isinstance(raw, bytes) else str(raw) for raw in await redis.smembers(first_key(day))}


def parse_pending(raw: dict) -> dict[str, dict]:
    out = {}
    for field, value in (raw or {}).items():
        name = field.decode() if isinstance(field, bytes) else str(field)
        try:
            data = json.loads(value.decode() if isinstance(value, bytes) else value)
        except (ValueError, AttributeError):
            continue
        if isinstance(data, dict):
            out[name] = data
    return out
