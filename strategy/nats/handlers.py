from __future__ import annotations

import asyncio
import logging
from typing import Any

from core.messaging.messaging import STRATEGIES_DESIRED, decode, encode
from strategy.supervisor.supervisor import Supervisor, validate_run

log = logging.getLogger("volrix.strategy")


class StrategyService:
    def __init__(self, nc: Any, supervisor: Supervisor) -> None:
        self.nc = nc
        self.supervisor = supervisor
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: set[asyncio.Task] = set()

    def lock_for(self, strategy_id: str) -> asyncio.Lock:
        return self.locks.setdefault(strategy_id, asyncio.Lock())

    def background(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def start(self, run: dict[str, Any]) -> None:
        async with self.lock_for(str(run["strategy_id"])):
            await asyncio.to_thread(self.supervisor.start, run)

    async def stop(self, strategy_id: str, squareoff: bool) -> None:
        async with self.lock_for(strategy_id):
            await asyncio.to_thread(self.supervisor.stop, strategy_id, squareoff)

    async def dispatch(self, data: dict[str, Any]) -> dict[str, Any]:
        op = data.get("op")
        if op == "ping":
            return {"ok": True, "service": "strategy", "runs": self.supervisor.running_count()}
        if op == "status":
            return {"ok": True, "runs": self.supervisor.status()}
        if op == "start":
            run = data.get("run")
            problem = validate_run(run)
            if problem:
                return {"ok": False, "error": problem}
            run = {**run, "strategy_id": str(run["strategy_id"]), "run_id": str(run["run_id"])}
            self.background(self.start(run))
            return {"ok": True, "run_id": run["run_id"]}
        if op == "stop":
            strategy_id = str(data.get("strategy_id") or "").strip()
            if not strategy_id:
                return {"ok": False, "error": "Say which strategy to stop (strategy_id)."}
            known = self.supervisor.knows(strategy_id)
            squareoff = bool(data.get("squareoff"))
            if known or squareoff:
                self.background(self.stop(strategy_id, squareoff))
            return {"ok": True, "running": known}
        if op == "forget":
            strategy_id = str(data.get("strategy_id") or "").strip()
            if not strategy_id:
                return {"ok": False, "error": "Say which strategy to forget (strategy_id)."}
            async with self.lock_for(strategy_id):
                forgot = self.supervisor.forget(strategy_id)
            if not forgot:
                return {"ok": False, "error": "The strategy service still runs this strategy; stop it first."}
            self.locks.pop(strategy_id, None)
            return {"ok": True}
        return {"ok": False, "error": f"Unknown operation {op!r}."}

    async def handle(self, message) -> None:
        try:
            reply = await self.dispatch(decode(message.data))
        except Exception:
            log.exception("strategy.rpc failed")
            reply = {"ok": False, "error": "The strategy service failed to handle this request."}
        try:
            await message.respond(encode(reply))
        except Exception as exc:
            log.warning("Couldn't answer on strategy.rpc (%s)", type(exc).__name__)

    async def on_event(self, message) -> None:
        strategy_id = message.subject.rsplit(".", 1)[-1]
        self.supervisor.on_event(strategy_id, decode(message.data))

    async def on_calendar(self, _message) -> None:
        self.supervisor.wake_parked()

    async def resume_desired(self, stop: asyncio.Event) -> None:
        delay = 1.0
        while not stop.is_set():
            data = None
            try:
                reply = await self.nc.request(STRATEGIES_DESIRED, b"{}", timeout=10)
                data = decode(reply.data)
            except Exception as exc:
                log.info("Waiting for the backend to list the strategies to run (%s)", type(exc).__name__)
            if data is not None and data.get("ok"):
                runs = [run for run in data.get("runs") or [] if validate_run(run) is None]
                started = 0
                for run in runs:
                    run = {**run, "strategy_id": str(run["strategy_id"]), "run_id": str(run["run_id"])}
                    if not self.supervisor.knows(run["strategy_id"]):
                        await self.start(run)
                        started += 1
                log.info("Resumed %d strategy run(s)", started)
                return
            if data is not None:
                log.warning("The backend couldn't list the strategies to run: %s", data.get("error"))
            try:
                await asyncio.wait_for(stop.wait(), delay)
            except TimeoutError:
                pass
            delay = min(delay * 2, 15)
