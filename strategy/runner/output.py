from __future__ import annotations

import io
import logging
import threading
from collections.abc import Callable
from typing import Any

from strategy.nats.events import LOG_LINE_LIMIT, Events

LIBRARY_LOGGERS = ("nats", "asyncio", "redis", "urllib3", "numba", "polars", "filelock", "httpx", "httpcore")


class LineWriter(io.TextIOBase):
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, sink: Callable[[str, str], None], level: str = "print") -> None:
        super().__init__()
        self.sink = sink
        self.level = level
        self.partial = ""
        self.lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, text: Any) -> int:
        if not isinstance(text, str):
            text = str(text)
        with self.lock:
            self.partial += text
            complete: list[str] = []
            if "\n" in self.partial:
                *complete, self.partial = self.partial.split("\n")
            if len(self.partial) > LOG_LINE_LIMIT:
                complete.append(self.partial)
                self.partial = ""
        for line in complete:
            self.sink(line.rstrip("\r"), self.level)
        return len(text)

    def flush(self) -> None:
        return None

    def finish(self) -> None:
        with self.lock:
            rest, self.partial = self.partial, ""
        if rest:
            self.sink(rest, self.level)


class EventLogHandler(logging.Handler):
    def __init__(self, events: Events) -> None:
        super().__init__(logging.INFO)
        self.events = events
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.WARNING and record.name.startswith(LIBRARY_LOGGERS):
            return
        if record.levelno >= logging.ERROR:
            level = "error"
        elif record.levelno >= logging.WARNING:
            level = "warning"
        else:
            level = "info"
        try:
            self.events.log(self.format(record), level, keep_tail=record.exc_info is not None)
        except Exception:
            self.handleError(record)
