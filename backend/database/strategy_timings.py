from __future__ import annotations

KEY = "strategy:timings:{strategy_id}"


async def push_timing(redis, strategy_id: int, entry: str, keep: int, ttl: int) -> None:
    name = KEY.format(strategy_id=strategy_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.lpush(name, entry)
        pipe.ltrim(name, 0, keep - 1)
        pipe.expire(name, ttl)
        await pipe.execute()


async def recent_timings(redis, strategy_id: int, count: int) -> list[bytes | str]:
    return await redis.lrange(KEY.format(strategy_id=strategy_id), 0, count - 1)
