from __future__ import annotations

import json
import logging
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from multiprocessing.connection import Connection, Pipe, wait
from pathlib import Path
from time import monotonic
from typing import Any

from core.catalog.instruments import INSTRUMENTS_FILE, instruments_root
from strategy.sdk.market.instruments import QUERIES, InstrumentReader, encode_answer

log = logging.getLogger("volrix.strategy")

MAX_REQUEST = 4096
MAX_VALUE = 256
KEPT_DAYS = 2
KEPT_ANSWERS = 512
IDLE_WAIT = 0.5
START_WAIT = 120.0
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class Link:
    parent: Connection
    child: Connection
    process: Any = None
    opened: float = 0.0


class InstrumentService:
    def __init__(self, data_dir: Path | str, keep: int = KEPT_DAYS, answers: int = KEPT_ANSWERS) -> None:
        self.root = instruments_root(data_dir)
        self.keep = max(1, keep)
        self.kept_answers = max(1, answers)
        self.readers: OrderedDict[str, InstrumentReader] = OrderedDict()
        self.answers: OrderedDict[tuple, str] = OrderedDict()
        self.links: list[Link] = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None

    def open(self) -> Connection:
        parent, child = Pipe(duplex=True)
        with self.lock:
            self.links.append(Link(parent, child, opened=monotonic()))
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.serve, name="instrument lookups", daemon=True)
                self.thread.start()
        self.wake.set()
        return child

    def watch(self, child: Connection, process: Any) -> None:
        with self.lock:
            for link in self.links:
                if link.child is child:
                    link.process = process

    def tidy(self) -> list[Link]:
        now = monotonic()
        with self.lock:
            kept = []
            for link in self.links:
                process = link.process
                started = process is not None and getattr(process, "pid", None) is not None
                if started and not link.child.closed:
                    link.child.close()
                abandoned = not started and now - link.opened > START_WAIT
                if link.parent.closed or abandoned:
                    link.parent.close()
                    if not link.child.closed:
                        link.child.close()
                    continue
                kept.append(link)
            self.links = kept
            return list(kept)

    def serve(self) -> None:
        while True:
            links = self.tidy()
            if not links:
                self.wake.wait(IDLE_WAIT)
                self.wake.clear()
                continue
            try:
                ready = wait([link.parent for link in links], IDLE_WAIT)
            except OSError:
                continue
            for connection in ready:
                self.answer(connection)

    def answer(self, connection: Connection) -> None:
        try:
            raw = connection.recv_bytes(MAX_REQUEST)
        except (EOFError, OSError):
            connection.close()
            return
        reply = self.reply(raw)
        try:
            connection.send_bytes(reply.encode())
        except OSError:
            connection.close()

    def reply(self, raw: bytes) -> str:
        try:
            request = json.loads(raw)
        except ValueError:
            return json.dumps([None, "error", "The instrument lookup wasn't valid JSON."])
        if not isinstance(request, list) or len(request) != 4:
            return json.dumps([None, "error", "The instrument lookup has the wrong shape."])
        ident, day, kind, value = request
        if type(ident) is not int:
            ident = None
        if type(day) is not str or not DAY.fullmatch(day):
            return json.dumps([ident, "error", "The instrument lookup names no valid day."])
        if kind not in QUERIES or type(value) is not str or len(value) > MAX_VALUE:
            return json.dumps([ident, "error", "The instrument lookup isn't one the service answers."])
        try:
            found = self.lookup(day, kind, value)
        except Exception as exc:
            log.warning("Instrument lookup %s %s on %s failed: %s", kind, value, day, exc)
            return json.dumps([ident, "error", f"Instruments of {day} aren't readable ({type(exc).__name__})."])
        return f"[{json.dumps(ident)},\"ok\",{found}]"

    def reader(self, day: str) -> InstrumentReader:
        folder = self.root / day
        path = folder / INSTRUMENTS_FILE
        stat = path.stat()
        signature = (stat.st_mtime_ns, stat.st_size)
        with self.lock:
            reader = self.readers.get(day)
            if reader is None or reader.signature != signature:
                reader = self.readers[day] = InstrumentReader(folder)
                self.answers = OrderedDict((key, text) for key, text in self.answers.items() if key[0] != day)
            self.readers.move_to_end(day)
            while len(self.readers) > self.keep:
                old, _ = self.readers.popitem(last=False)
                self.answers = OrderedDict((key, text) for key, text in self.answers.items() if key[0] != old)
            return reader

    def lookup(self, day: str, kind: str, value: str) -> str:
        reader = self.reader(day)
        key = (day, reader.signature, kind, value)
        with self.lock:
            text = self.answers.get(key)
            if text is not None:
                self.answers.move_to_end(key)
                return text
        text = json.dumps(encode_answer(reader.query(kind, value)))
        with self.lock:
            self.answers[key] = text
            while len(self.answers) > self.kept_answers:
                self.answers.popitem(last=False)
        return text
