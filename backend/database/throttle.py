from __future__ import annotations

COUNT_PREFIX = "auth:throttle:count:"
HOLD_PREFIX = "auth:throttle:hold:"


async def count(redis, bucket: str, forget_after: int) -> int:
    name = COUNT_PREFIX + bucket
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(name)
        pipe.expire(name, forget_after)
        counted, _ = await pipe.execute()
    return int(counted)


async def uncount(redis, bucket: str, forget_after: int) -> None:
    name = COUNT_PREFIX + bucket
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(name, -1)
        pipe.expire(name, forget_after)
        left, _ = await pipe.execute()
    if int(left) <= 0:
        await redis.delete(name)


async def hold(redis, bucket: str, seconds: int) -> bool:
    return bool(await redis.set(HOLD_PREFIX + bucket, "1", nx=True, ex=seconds))


async def held_for(redis, bucket: str) -> int:
    return max(0, int(await redis.ttl(HOLD_PREFIX + bucket)))


async def release(redis, bucket: str) -> None:
    await redis.delete(HOLD_PREFIX + bucket)


async def forget(redis, bucket: str) -> None:
    await redis.delete(COUNT_PREFIX + bucket, HOLD_PREFIX + bucket)


async def counted(redis, bucket: str) -> int:
    value = await redis.get(COUNT_PREFIX + bucket)
    return int(value) if value else 0
