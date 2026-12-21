from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from core.messaging.messaging import STRATEGY_EVENT
from strategy.config.settings import DEFAULT_MAX_RSS_MB
from strategy.models.child import Child
from strategy.runner.constants import PARKED, SERVICE_STOPPING, START_FAILED
from strategy.supervisor.process import interrupt, read_rss_mb

log = logging.getLogger("volrix.strategy")

STOP_GRACE = 10.0
KILL_WAIT = 3.0
MAX_RESTARTS = 3
RESTART_WINDOW = 600.0
BACKOFF = (5.0, 15.0, 30.0)
MEMORY_CHECK = 5.0
PARK_FALLBACK = 60.0


def utc_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def validate_run(run: Any) -> str | None:
    if not isinstance(run, dict):
        return "The run must be an object."
    if not str(run.get("strategy_id") or "").strip():
        return "The run has no strategy_id."
    if not str(run.get("run_id") or "").strip():
        return "The run has no run_id."
    if not str(run.get("code") or "").strip():
        return "The run has no code."
    return None


class Supervisor:
    def __init__(
        self,
        factory: Any,
        publish: Callable[[str, dict[str, Any], str | None], None],
        alert: Callable[[dict[str, Any]], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        max_rss: float = DEFAULT_MAX_RSS_MB,
        rss: Callable[[int | None], float | None] = read_rss_mb,
        stop_grace: float = STOP_GRACE,
        backoff: tuple[float, ...] = BACKOFF,
        max_restarts: int = MAX_RESTARTS,
        restart_window: float = RESTART_WINDOW,
        squareoff_legs: Callable[[str], str | None] | None = None,
        end_continuation: Callable[[str], bool] | None = None,
    ) -> None:
        self.factory = factory
        self.squareoff_legs = squareoff_legs
        self.end_continuation = end_continuation
        self.publish = publish
        self.alert = alert
        self.clock = clock
        self.wall = wall
        self.max_rss = max_rss
        self.rss = rss
        self.stop_grace = stop_grace
        self.backoff = backoff
        self.max_restarts = max_restarts
        self.restart_window = restart_window
        self.children: dict[str, Child] = {}
        self.lock = threading.RLock()
        self.next_memory_check = 0.0

    def publish_status(self, child: Child, state: str, message: str | None) -> None:
        payload = {
            "type": "status",
            "strategy_id": child.strategy_id,
            "run_id": child.run_id,
            "state": state,
            "message": message,
            "at": utc_iso(),
            "last_candle": child.last_candle,
        }
        msg_id = f"sv:{child.run_id}:{uuid.uuid4().hex[:10]}"
        self.publish(STRATEGY_EVENT.format(strategy_id=child.strategy_id), payload, msg_id)

    def raise_update(self, child: Child, level: str, kind: str, title: str, message: str) -> None:
        self.alert(
            {
                "level": level,
                "category": "strategies",
                "title": title,
                "message": message,
                "dedupe_key": f"strategy:{child.strategy_id}:{kind}",
                "cooldown": 60,
                "at": utc_iso(),
            }
        )

    def running_count(self) -> int:
        with self.lock:
            return sum(1 for child in self.children.values() if child.alive())

    def knows(self, strategy_id: str) -> bool:
        with self.lock:
            return strategy_id in self.children

    def status(self) -> list[dict[str, Any]]:
        with self.lock:
            return [child.to_status() for child in self.children.values()]

    def forget(self, strategy_id: str) -> bool:
        with self.lock:
            child = self.children.get(strategy_id)
            if child is not None and (child.alive() or child.restart_at is not None):
                return False
            self.children.pop(strategy_id, None)
            return True

    def start(self, run: dict[str, Any]) -> Child:
        strategy_id = str(run["strategy_id"])
        with self.lock:
            existing = self.children.get(strategy_id)
            if existing is not None and existing.run_id == str(run["run_id"]) and existing.alive():
                return existing
        if existing is not None:
            self.stop(strategy_id, squareoff=False)
        child = Child(run=run)
        with self.lock:
            self.children[strategy_id] = child
            self.launch(child)
        return child

    def launch(self, child: Child) -> None:
        child.stopping = False
        child.parked = False
        child.resume_at = None
        child.restart_at = None
        child.exit_code = None
        child.killed_for_memory = False
        child.error = None
        child.state = "starting"
        child.started_at = utc_iso()
        try:
            child.squareoff = self.factory.event()
            child.process = self.factory.process(child.run, child.squareoff)
            child.process.start()
        except Exception as exc:
            log.exception("Couldn't start strategy %s", child.strategy_id)
            child.process = None
            child.state = "crashed"
            child.error = f"The process couldn't start ({type(exc).__name__}: {exc})."
            child.exit_code = -1
            self.publish_status(child, "crashed", child.error)
            self.raise_update(child, "critical", "crashed", f"{child.name} couldn't start", child.error)
            return
        log.info("Started strategy %s (run %s, pid %s)", child.strategy_id, child.run_id, child.pid)

    def stop(self, strategy_id: str, squareoff: bool = False, shutdown: bool = False) -> bool:
        with self.lock:
            child = self.children.get(strategy_id)
        if child is None:
            if squareoff:
                self.squareoff_directly(strategy_id, f"Strategy {strategy_id}")
            return False
        with self.lock:
            child.stopping = True
            child.restart_at = None
            process = child.process
            alive = child.alive()
            if alive:
                if squareoff and child.squareoff is not None:
                    child.squareoff.set()
                child.state = "stopping"
                try:
                    interrupt(process) if shutdown else process.terminate()
                except Exception:
                    log.warning("Couldn't signal strategy %s", strategy_id)
        killed = self.wait_or_kill(process) if alive else False
        with self.lock:
            if self.children.get(strategy_id) is child:
                del self.children[strategy_id]
        child.state = "stopped"
        if squareoff and (killed or not alive or process.exitcode == PARKED):
            self.squareoff_directly(strategy_id, child.name)
        reason = SERVICE_STOPPING if shutdown else "Stopped by the user"
        if killed:
            self.publish_status(
                child,
                "stopped",
                f"{reason} The process didn't stop within {self.stop_grace:g} s and was killed.",
            )
        elif not alive and not shutdown:
            self.publish_status(child, "stopped", reason)
        elif alive and process.exitcode == PARKED and not shutdown:
            self.publish_status(child, "stopped", reason)
        elif alive and process.exitcode not in (0, None, PARKED):
            self.publish_status(
                child, "stopped", f"{reason} The process exited with code {process.exitcode}."
            )
        log.info(
            "Stopped strategy %s (run %s)%s", strategy_id, child.run_id, " by killing it" if killed else ""
        )
        return True

    def squareoff_directly(self, strategy_id: str, name: str) -> None:
        if self.end_continuation is not None:
            try:
                if self.end_continuation(strategy_id):
                    log.info("Strategy %s: the square-off ends its positional continuation", strategy_id)
            except Exception:
                log.warning(
                    "Strategy %s: couldn't end its positional continuation", strategy_id, exc_info=True
                )
        if self.squareoff_legs is None:
            return
        problem = self.squareoff_legs(strategy_id)
        if problem is None:
            log.info("Squared off strategy %s through the leg handler", strategy_id)
            return
        log.error("Couldn't square off strategy %s: %s", strategy_id, problem)
        self.alert(
            {
                "level": "critical",
                "category": "strategies",
                "title": f"{name}: square-off failed",
                "message": f"Square off its legs on the Positions page. {problem}",
                "dedupe_key": f"strategy:{strategy_id}:squareoff",
                "cooldown": 60,
                "at": utc_iso(),
            }
        )

    def wait_or_kill(self, process: Any) -> bool:
        process.join(self.stop_grace)
        if not process.is_alive():
            return False
        try:
            process.kill()
        except Exception:
            pass
        process.join(KILL_WAIT)
        return True

    def stop_all(self) -> None:
        with self.lock:
            strategy_ids = list(self.children)
        threads = [
            threading.Thread(target=self.stop, args=(strategy_id, False, True), daemon=True)
            for strategy_id in strategy_ids
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(self.stop_grace + KILL_WAIT + 2)

    def on_event(self, strategy_id: str, payload: dict[str, Any]) -> None:
        with self.lock:
            child = self.children.get(strategy_id)
            if child is None or str(payload.get("run_id")) != child.run_id:
                return
            if payload.get("type") == "status" and payload.get("resume_at"):
                self.note_resume(child, payload["resume_at"])
            if payload.get("type") == "status":
                state = payload.get("state")
                if payload.get("last_candle"):
                    child.last_candle = payload["last_candle"]
                if not state or (child.stopping and state not in ("stopping", "stopped")):
                    return
                if child.exit_code is not None and state != "crashed":
                    return
                child.state = state
                if state == "crashed":
                    child.error = payload.get("message") or child.error
            elif payload.get("type") == "log":
                for line in payload.get("lines") or []:
                    if isinstance(line, dict) and line.get("text"):
                        child.lines.append(str(line["text"])[-300:])

    def poll(self) -> None:
        now = self.clock()
        with self.lock:
            for child in list(self.children.values()):
                if child.stopping:
                    continue
                if child.process is not None and child.exit_code is None and not child.alive():
                    self.handle_exit(child, now)
                elif child.restart_at is not None and now >= child.restart_at:
                    self.relaunch(child)
        if now >= self.next_memory_check:
            self.next_memory_check = now + MEMORY_CHECK
            self.check_memory()

    def recent(self, child: Child) -> str:
        lines = [line.strip().splitlines()[-1] for line in list(child.lines)[-3:] if line.strip()]
        return " | ".join(lines)

    def handle_exit(self, child: Child, now: float) -> None:
        code = child.process.exitcode
        child.exit_code = code
        if child.killed_for_memory:
            child.state = "crashed"
            self.publish_status(child, "crashed", child.error)
            self.raise_update(
                child, "critical", "crashed", f"{child.name} stopped: too much memory", child.error
            )
            log.error("Strategy %s: %s", child.strategy_id, child.error)
            return
        if code == START_FAILED:
            child.state = "crashed"
            reason = child.error or "The strategy couldn't start."
            child.error = reason
            self.raise_update(child, "critical", "crashed", f"{child.name} couldn't start", reason)
            log.error("Strategy %s couldn't start: %s", child.strategy_id, reason)
            return
        if code == PARKED:
            child.parked = True
            child.state = "waiting"
            child.restart_at = now + self.resume_delay(child)
            log.info(
                "Strategy %s is parked until the market opens; it starts again in %.0f s",
                child.strategy_id,
                child.restart_at - now,
            )
            return
        if code == 0:
            child.state = "stopped"
            del self.children[child.strategy_id]
            log.info("Strategy %s exited by itself", child.strategy_id)
            return
        how = f"was killed by signal {-code}" if code is not None and code < 0 else f"exited with code {code}"
        message = f"The process {how}."
        recent = self.recent(child)
        if recent:
            message += f" Last lines: {recent}"
        child.crashes = [at for at in child.crashes if now - at < self.restart_window] + [now]
        child.state = "crashed"
        child.error = message
        count = len(child.crashes)
        if count > self.max_restarts:
            final = (
                f"{message} It crashed {count} times in {self.restart_window / 60:g} minutes; not restarting."
            )
            child.error = final
            self.publish_status(child, "crashed", final)
            self.raise_update(child, "critical", "crashed", f"{child.name} crashed", final)
            log.error("Strategy %s: %s", child.strategy_id, final)
            return
        delay = self.backoff[min(count - 1, len(self.backoff) - 1)]
        child.restart_at = now + delay
        child.state = "starting"
        note = f"{message} Restarting in {delay:g} s (restart {count} of {self.max_restarts})."
        self.publish_status(child, "starting", note)
        self.raise_update(child, "warning", "restarting", f"{child.name} crashed and restarts", note)
        log.warning("Strategy %s: %s", child.strategy_id, note)

    def note_resume(self, child: Child, value: Any) -> None:
        try:
            child.resume_at = datetime.fromisoformat(str(value)).timestamp()
        except ValueError:
            return
        if child.parked and child.restart_at is not None:
            child.restart_at = self.clock() + self.resume_delay(child)

    def resume_delay(self, child: Child) -> float:
        if child.resume_at is None:
            return PARK_FALLBACK
        return max(0.0, child.resume_at - self.wall())

    def wake_parked(self) -> int:
        now = self.clock()
        woken = 0
        with self.lock:
            for child in self.children.values():
                if child.parked and child.restart_at is not None and not child.stopping:
                    child.restart_at = now
                    woken += 1
        if woken:
            log.info("The market calendar changed: starting %d parked strategy process(es) again", woken)
        return woken

    def relaunch(self, child: Child) -> None:
        params = dict(child.run.get("params") or {})
        params["fresh"] = False
        child.run = {**child.run, "params": params}
        log.info("Restarting strategy %s (run %s)", child.strategy_id, child.run_id)
        self.launch(child)

    def check_memory(self) -> None:
        with self.lock:
            children = [c for c in self.children.values() if c.alive() and not c.stopping]
        for child in children:
            used = self.rss(child.pid)
            child.memory_mb = used
            if used is None or used <= self.max_rss:
                continue
            with self.lock:
                child.killed_for_memory = True
                child.error = (
                    f"It used {used:.0f} MB of memory (the limit is {self.max_rss:.0f} MB), so it was stopped. "
                    "Its legs stay protected by the leg handler."
                )
                try:
                    child.process.kill()
                except Exception:
                    pass
