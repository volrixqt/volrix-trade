from __future__ import annotations

from core.strategies.controls import controls_key
from core.strategies.schedule import day_overrides_key
from core.strategies.variables import continue_key, variables_key

from .strategy_timings import KEY as TIMINGS_KEY


def strategy_keys(strategy_id: int | str) -> list[str]:
    return [
        variables_key(strategy_id),
        continue_key(strategy_id),
        day_overrides_key(strategy_id),
        controls_key(strategy_id),
        TIMINGS_KEY.format(strategy_id=strategy_id),
    ]


async def delete_strategy_keys(redis, strategy_id: int | str) -> None:
    await redis.delete(*strategy_keys(strategy_id))
