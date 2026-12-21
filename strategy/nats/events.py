from __future__ import annotations

import itertools
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from core.messaging.messaging import STRATEGY_EVENT

LOG_LINE_LIMIT = 2000
LOG_BURST = 200
LOG_FLUSH_EVERY = 0.5
LOG_EVENT_CHARS = 200_000

LOG_LEVELS = {
    "info": "info",
    "debug": "info",
    "warning": "warning",
    "warn": "warning",
    "error": "error",
    "critical": "error",
    "exception": "error",
    "print": "print",
}


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def chunk_lines(lines: list[dict[str, Any]], limit: int = LOG_EVENT_CHARS) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for line in lines:
        length = len(line["text"]) + 64
        if current and size + length > limit:
            chunks.append(current)
            current, size = [], 0
        current.append(line)
        size += length
    if current:
        chunks.append(current)
    return chunks


class LogBuffer:
    def __init__(
        self, send: Callable[[list[dict[str, Any]]], None], clock: Callable[[], float] = time.monotonic
    ):
        self.send = send
        self.clock = clock
        self.lock = threading.Lock()
        self.flush_lock = threading.Lock()
        self.lines: list[dict[str, Any]] = []
        self.window_start: float | None = None
        self.window_count = 0
        self.dropped = 0
        self.dropped_total = 0
        self.last_flush: float | None = None

    @staticmethod
    def line(text: str, level: str, update: str | None = None) -> dict[str, Any]:
        line = {"at": iso_now(), "level": level, "text": text}
        if update:
            line["update"] = update
        return line

    def _note_drops(self) -> None:
        if self.dropped:
            self.lines.append(
                self.line(
                    f"Dropped {self.dropped} log line(s): more than {LOG_BURST} lines in one second.",
                    "warning",
                )
            )
            self.dropped = 0

    def _roll(self, now: float) -> None:
        if self.window_start is None or now - self.window_start >= 1.0:
            self._note_drops()
            self.window_start = now
            self.window_count = 0

    def add(self, text: Any, level: str = "info", keep_tail: bool = False, update: str | None = None) -> None:
        text = str(text)
        if len(text) > LOG_LINE_LIMIT:
            cut = len(text) - LOG_LINE_LIMIT
            if keep_tail:
                text = f"… ({cut} characters cut) " + text[-LOG_LINE_LIMIT:]
            else:
                text = text[:LOG_LINE_LIMIT] + f" … ({cut} more characters)"
        with self.lock:
            self._roll(self.clock())
            if self.window_count >= LOG_BURST:
                self.dropped += 1
                self.dropped_total += 1
                return
            self.window_count += 1
            self.lines.append(self.line(text, level, update))

    def flush(self, force: bool = False) -> int:
        with self.flush_lock:
            with self.lock:
                now = self.clock()
                if not force and self.last_flush is not None and now - self.last_flush < LOG_FLUSH_EVERY:
                    return 0
                if force:
                    self._note_drops()
                else:
                    self._roll(now)
                lines, self.lines = self.lines, []
                if lines:
                    self.last_flush = now
            for chunk in chunk_lines(lines):
                self.send(chunk)
            return len(lines)


class Events:
    def __init__(
        self,
        transport: Any,
        strategy_id: str,
        run_id: str,
        clock: Callable[[], float] = time.monotonic,
        echo: Any = None,
    ) -> None:
        self.transport = transport
        self.strategy_id = str(strategy_id)
        self.run_id = str(run_id)
        self.subject = STRATEGY_EVENT.format(strategy_id=self.strategy_id)
        self.nonce = uuid.uuid4().hex[:6]
        self.sequence = itertools.count(1)
        self.logs = LogBuffer(self._send_lines, clock)
        self.echo = echo
        self.state: str | None = None
        self.message: str | None = None
        self.last_candle: str | None = None
        self.stopping = threading.Event()
        self.flusher: threading.Thread | None = None

    def _msg_id(self, kind: str) -> str:
        return f"{kind}:{self.run_id}:{self.nonce}:{next(self.sequence)}"

    def _send_lines(self, lines: list[dict[str, Any]]) -> None:
        payload = {"type": "log", "strategy_id": self.strategy_id, "run_id": self.run_id, "lines": lines}
        self.transport.publish(self.subject, payload, msg_id=self._msg_id("l"), jetstream=True)

    def log(self, text: Any, level: str = "info", keep_tail: bool = False, update: str | None = None) -> None:
        level = LOG_LEVELS.get(str(level).lower(), "info")
        self.logs.add(text, level, keep_tail, update)
        if self.echo is not None and level != "print":
            try:
                self.echo.write(f"[strategy {self.strategy_id}] {level}: {text}\n")
                self.echo.flush()
            except (OSError, ValueError):
                pass

    def print_line(self, text: str, level: str = "print") -> None:
        self.logs.add(text, level)

    def status(
        self,
        state: str,
        message: str | None = None,
        last_candle: str | None = None,
        timing: dict[str, Any] | None = None,
        done: bool = False,
        resume_at: str | None = None,
    ) -> None:
        self.state = state
        self.message = message
        if last_candle is not None:
            self.last_candle = last_candle
        self.logs.flush(force=state in ("crashed", "stopped", "stopping"))
        payload = {
            "type": "status",
            "strategy_id": self.strategy_id,
            "run_id": self.run_id,
            "state": state,
            "message": message,
            "at": iso_now(),
            "last_candle": self.last_candle,
        }
        if timing is not None:
            payload["timing"] = timing
        if done:
            payload["done"] = True
        if resume_at is not None:
            payload["resume_at"] = resume_at
        self.transport.publish(self.subject, payload, msg_id=self._msg_id("s"), jetstream=True)

    def flush(self, force: bool = False) -> int:
        return self.logs.flush(force)

    def start(self) -> None:
        self.flusher = threading.Thread(target=self._flush_loop, name="log flusher", daemon=True)
        self.flusher.start()

    def _flush_loop(self) -> None:
        while not self.stopping.wait(LOG_FLUSH_EVERY):
            try:
                self.logs.flush()
            except Exception:
                pass

    def close(self) -> None:
        self.stopping.set()
        if self.flusher is not None:
            self.flusher.join(2)
        self.logs.flush(force=True)
