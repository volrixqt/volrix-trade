from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

from core.messaging.messaging import LEGS_RPC, decode, encode
from strategy.runner.constants import SQUAREOFF_REMARK

LEG_TIMEOUT = 3.0
LEG_ATTEMPTS = 3


def leg_squareoff(nc: Any, loop: asyncio.AbstractEventLoop) -> Callable[[str], str | None]:
    def squareoff(strategy_id: str) -> str | None:
        payload = {
            "op": "squareoff",
            "cmd_id": f"sv:{strategy_id}:{uuid.uuid4().hex[:16]}",
            "strategy_id": strategy_id,
            "remark": SQUAREOFF_REMARK,
            "reason": "squareoff",
        }
        problem = "The leg handler didn't answer."
        for _ in range(LEG_ATTEMPTS):
            future = asyncio.run_coroutine_threadsafe(
                nc.request(LEGS_RPC, encode(payload), timeout=LEG_TIMEOUT), loop
            )
            try:
                reply = decode(future.result(LEG_TIMEOUT + 2).data)
            except Exception as exc:
                future.cancel()
                problem = f"The leg handler didn't answer ({type(exc).__name__})."
                time.sleep(0.5)
                continue
            if reply.get("ok"):
                return None
            return str(reply.get("error") or "The leg handler refused the square-off.")
        return problem

    return squareoff
