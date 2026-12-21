from __future__ import annotations

import asyncio
import importlib
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from core.scheduling.market_calendar import Calendar

from ..config.download import INGEST_BACKOFF, INGEST_BACKOFF_MAX, INGEST_TRIES
from ..config.greeks import MAX_ERROR
from ..database.greeks import read_unit, write_output, write_straddles
from .units import INPUT_NAME, UnitFailed, unit_days

log = logging.getLogger("volrix.history")


ENGINE = "market_data.history.greeks.replay"
LOAD = "load"
IDLE = "idle"
CALCULATING = "calculating"


def load_engine() -> Any:
    try:
        return importlib.import_module(ENGINE)
    except ImportError as exc:
        log.warning(
            "Greeks for the stored history need the greeks image (NumPy, numba, SciPy); "
            "this container can't calculate them (%s)",
            exc,
        )
        return None


Call = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class GreeksStep:
    def __init__(
        self,
        next_unit: Call,
        store_unit: Call,
        spool: Path,
        calendar: Callable[[], Calendar],
        engine: Any = LOAD,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self.next_unit = next_unit
        self.store_unit = store_unit
        self.spool = Path(spool)
        self.calendar = calendar
        self.engine = engine
        self.sleep = sleep
        self.available: bool | None = None if engine == LOAD else engine is not None
        self.state = IDLE
        self.unit: dict[str, Any] | None = None
        self.done = 0
        self.rows = 0
        self.pending = 0
        self.failed = 0
        self.last_error: str | None = None
        self.started_at: datetime | None = None
        self.seconds: float | None = None
        self.halt = asyncio.Event()
        self.task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(
        self, yield_to: Callable[[], bool] = lambda: False, busy: Callable[[], list[str]] = list
    ) -> asyncio.Task:
        self.halt.clear()
        self.task = asyncio.create_task(self.run(yield_to, busy), name="history greeks")
        return self.task

    def stop(self) -> None:
        self.halt.set()

    def status(self) -> dict[str, Any]:
        unit = None
        if self.unit is not None:
            unit = {k: self.unit.get(k) for k in ("id", "segment", "name", "start", "end")}
        return {
            "state": self.state,
            "available": self.available,
            "unit": unit,
            "done": self.done,
            "rows": self.rows,
            "pending": self.pending,
            "failed": self.failed,
            "last_error": self.last_error,
            "started_at": self.started_at.isoformat(timespec="seconds") if self.started_at else None,
            "seconds": self.seconds,
        }

    async def ready(self) -> Any:
        if self.engine == LOAD:
            self.engine = await asyncio.to_thread(load_engine)
            self.available = self.engine is not None
        return self.engine

    async def pause(self, seconds: float) -> None:
        if self.sleep is not None:
            await self.sleep(seconds)
            return
        try:
            await asyncio.wait_for(self.halt.wait(), seconds)
        except TimeoutError:
            pass

    async def ask(self, call: Call, payload: dict[str, Any]) -> dict[str, Any]:
        error = "no answer"
        for attempt in range(INGEST_TRIES):
            try:
                reply = await call(payload)
            except Exception as exc:
                log.exception("Greeks: a store call failed")
                reply = {"ok": False, "error": f"failed ({type(exc).__name__})"}
            if reply.get("ok"):
                return reply
            error = str(reply.get("error") or "unknown error")
            name = getattr(call, "__name__", "call")
            log.warning("Greeks: %s failed (attempt %d): %s", name, attempt + 1, error)
            if self.halt.is_set() or attempt + 1 >= INGEST_TRIES:
                break
            await self.pause(min(INGEST_BACKOFF * 2**attempt, INGEST_BACKOFF_MAX))
            if self.halt.is_set():
                break
        raise UnitFailed(error)

    def calculate(self, engine: Any, unit: dict[str, Any]) -> tuple[str | None, int, str | None, int]:
        name = str(unit.get("file") or "")
        if not INPUT_NAME.fullmatch(name):
            raise UnitFailed(f"Bad Greeks input file name {name!r}.")
        source = self.spool / name
        contracts, bars = read_unit(source, engine.HistoryContract)
        if not len(bars["minute"]) or not any(c.instrument_type in ("CE", "PE") for c in contracts):
            return None, 0, None, 0
        segment, underlying = unit["segment"], unit["name"]
        out, found = engine.compute(segment, underlying, contracts, bars, self.calendar())
        output = f"greeks-out-{unit['id']}.csv"
        rows = write_output(self.spool / output, contracts, out)
        straddles, straddle_rows = None, 0
        if rows:
            straddles = f"straddles-out-{unit['id']}.csv"
            straddle_rows = write_straddles(self.spool / straddles, segment, underlying, found)
            if not straddle_rows:
                straddles = None
        return (output if rows else None), rows, straddles, straddle_rows

    def fail(self, unit: dict[str, Any], message: str) -> None:
        self.failed += 1
        self.last_error = f"{unit.get('name')} {unit.get('start')} – {unit.get('end')}: {message}"[:MAX_ERROR]

    def discard(self, *names: str | None) -> None:
        for name in names:
            if name:
                (self.spool / Path(name).name).unlink(missing_ok=True)

    async def run(
        self, yield_to: Callable[[], bool] = lambda: False, busy: Callable[[], list[str]] = list
    ) -> None:
        engine = await self.ready()
        if engine is None:
            return
        self.state = CALCULATING
        self.done = self.rows = self.failed = 0
        self.last_error = None
        began, announced = time.monotonic(), False
        skip: list[list[str]] = []
        try:
            while not self.halt.is_set() and not yield_to():
                waiting = busy()
                request: dict[str, Any] = {"skip": skip, **({"busy": waiting} if waiting else {})}
                try:
                    reply = await self.ask(self.next_unit, request)
                except UnitFailed as exc:
                    if not self.halt.is_set():
                        self.last_error = f"The store didn't hand out a unit: {exc}"[:MAX_ERROR]
                    break
                self.pending = int(reply.get("pending") or 0)
                unit = reply.get("unit")
                if not isinstance(unit, dict):
                    break
                if not announced:
                    announced = True
                    self.started_at, self.seconds = datetime.now(UTC), None
                    log.info("Greeks: calculating, %d unit(s) after %s %s", self.pending, unit.get("name"), unit.get("start"))
                self.unit = unit
                await self.process(engine, unit, skip)
        finally:
            self.state = IDLE
            self.unit = None
        if announced:
            self.seconds = round(time.monotonic() - began, 1)
            log.info(
                "Greeks: %d unit(s) calculated, %d failed, %d rows in %.0f s",
                self.done,
                self.failed,
                self.rows,
                self.seconds,
            )

    async def process(self, engine: Any, unit: dict[str, Any], skip: list[list[str]]) -> None:
        marker = [str(unit.get(k)) for k in ("segment", "name", "start", "end")]
        try:
            output, rows, straddles, straddle_rows = await asyncio.to_thread(self.calculate, engine, unit)
        except Exception as exc:
            log.exception(
                "Greeks for %s %s – %s failed", unit.get("name"), unit.get("start"), unit.get("end")
            )
            self.fail(unit, str(exc) or type(exc).__name__)
            skip.append(marker)
            self.discard(
                unit.get("file"), f"greeks-out-{unit.get('id')}.csv", f"straddles-out-{unit.get('id')}.csv"
            )
            return
        days = unit_days(date.fromisoformat(unit["start"]), date.fromisoformat(unit["end"]))
        payload = {
            "id": unit["id"],
            "segment": unit["segment"],
            "name": unit["name"],
            "start": unit["start"],
            "end": unit["end"],
            "file": output,
            "rows": rows,
            "straddles": straddles,
            "straddle_rows": straddle_rows,
            "days": [d.isoformat() for d in days],
        }
        try:
            reply = await self.ask(self.store_unit, payload)
        except UnitFailed as exc:
            self.fail(unit, f"The store couldn't keep the Greeks: {exc}")
            skip.append(marker)
            self.discard(output, straddles)
            return
        self.discard(output, straddles)
        if reply.get("stale"):
            skip.append(marker)
            return
        self.done += 1
        self.rows += int(reply.get("rows") or 0)
