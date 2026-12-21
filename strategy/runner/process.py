from __future__ import annotations

import logging
import multiprocessing.connection
import os
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from core.messaging.messaging import nats_url
from strategy.nats.events import Events
from strategy.nats.transport import Transport
from strategy.runner.build import build_runner
from strategy.runner.constants import PARKED, SERVICE_STOPPING, START_FAILED
from strategy.runner.errors import StartFailed, StopRequested
from strategy.runner.output import EventLogHandler, LineWriter

PARENT_GRACE = 15.0

PARENT_GONE = "Stopped because the strategy service went away."


def watch_parent(stop_with: Callable[[str], None], grace: float = PARENT_GRACE) -> threading.Thread | None:
    parent = multiprocessing.parent_process()
    if parent is None or parent.sentinel is None:
        return None

    def watch() -> None:
        multiprocessing.connection.wait([parent.sentinel])
        stop_with(PARENT_GONE)
        time.sleep(grace)
        os._exit(1)

    thread = threading.Thread(target=watch, name="parent watch", daemon=True)
    thread.start()
    return thread


def run_strategy(run: dict[str, Any], squareoff: Any = None, instruments: Any = None) -> None:
    strategy_id, run_id = str(run["strategy_id"]), str(run["run_id"])
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; a strategy needs NATS.")
    holder: dict[str, Any] = {"stop": False, "runner": None, "reason": None}

    def stop_with(reason: str | None) -> None:
        holder["stop"] = True
        if reason:
            holder["reason"] = reason
        if holder["runner"] is not None:
            holder["runner"].request_stop(reason)

    def on_signal(signum, _frame) -> None:
        stop_with(SERVICE_STOPPING if signum == signal.SIGINT else None)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    watch_parent(stop_with)
    transport = Transport(url, name=f"strategy-{strategy_id}")
    events = Events(transport, strategy_id, run_id, echo=sys.__stderr__)
    root = logging.getLogger()
    root.handlers[:] = [EventLogHandler(events)]
    root.setLevel(logging.INFO)
    original = sys.stdout, sys.stderr
    writers = LineWriter(events.print_line), LineWriter(events.print_line)
    sys.stdout, sys.stderr = writers
    code = 0
    try:
        if transport.open(stop=lambda: holder["stop"]):
            events.start()
            events.status("starting", "Starting")
            runner = build_runner(
                run, transport, events, squareoff, should_stop=lambda: holder["stop"], lookups=instruments
            )
            holder["runner"] = runner
            if holder["stop"]:
                runner.request_stop(holder["reason"])
            runner.prepare()
            runner.run_forever()
            runner.shutdown()
            if runner.parked_until is not None:
                code = PARKED
    except StopRequested:
        events.status("stopped", holder["reason"] or "Stopped before it finished starting")
    except StartFailed as exc:
        events.log(exc.details or exc.reason, "error", keep_tail=True)
        events.status("crashed", exc.reason)
        code = START_FAILED
    except Exception:
        events.log(f"The strategy process failed:\n{traceback.format_exc()}", "error", keep_tail=True)
        code = 1
    finally:
        for writer in writers:
            writer.finish()
        sys.stdout, sys.stderr = original
        events.close()
        transport.close()
    sys.exit(code)
