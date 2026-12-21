from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import traceback
from collections.abc import Callable
from types import FrameType

log = logging.getLogger("volrix.stall")

TICK_SECONDS = 0.5
STALL_SECONDS = 5.0
STACK_FRAMES = 15


class StallWatch:
    def __init__(
        self,
        stall: float = STALL_SECONDS,
        tick: float = TICK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        frames: Callable[[], dict[int, FrameType]] = sys._current_frames,
    ):
        self.stall = stall
        self.tick = tick
        self.clock = clock
        self.frames = frames
        self.beat = clock()
        self.loop_thread: int | None = None
        self.blocked_since: float | None = None
        self.stopping = threading.Event()
        self.thread: threading.Thread | None = None

    async def heartbeat(self) -> None:
        self.loop_thread = threading.get_ident()
        while True:
            self.beat = self.clock()
            await asyncio.sleep(self.tick)

    def stack(self) -> str:
        frame = self.frames().get(self.loop_thread) if self.loop_thread is not None else None
        if frame is None:
            return "  (the event loop's stack isn't available)\n"
        return "".join(traceback.format_stack(frame)[-STACK_FRAMES:])

    def check(self) -> None:
        beat = self.beat
        late = self.clock() - beat
        if late >= self.stall:
            if self.blocked_since is None:
                self.blocked_since = beat
                log.warning(
                    "The backend's event loop has been blocked for %.1f s. It is running:\n%s",
                    late,
                    self.stack(),
                )
        elif self.blocked_since is not None:
            log.warning("The backend's event loop ran again after %.1f s blocked", beat - self.blocked_since)
            self.blocked_since = None

    def watch(self) -> None:
        while not self.stopping.wait(self.tick):
            try:
                self.check()
            except Exception:
                log.exception("The event-loop stall check failed")

    def start(self) -> None:
        self.thread = threading.Thread(target=self.watch, name="stall-watch", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
