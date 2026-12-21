from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from typing import Any

from pydantic import TypeAdapter

from core.marketdata.daily import encode_daily
from core.marketdata.reads import PART_ROOM, compress_body, encode_part, encode_reply, split_body
from core.messaging.messaging import (
    HISTORY_CANDLES,
    HISTORY_CONTINUOUS,
    HISTORY_DAILY,
    HISTORY_DELETE,
    HISTORY_READ,
    HISTORY_READ_PART,
    decode,
    encode,
)
from core.security.signing import require

from ..config.store import DEFAULT_MAX_PAYLOAD, PARTS_BYTES, PARTS_KEEP, READS_AT_ONCE
from ..reads.candles import answer
from ..reads.continuous import answer_continuous, continuous_reply
from ..reads.daily import answer as answer_daily
from ..reads.views import ViewError

log = logging.getLogger("volrix.history.read")

ENCODER = TypeAdapter(dict[str, Any])


def json_body(value: dict[str, Any]) -> bytes:
    return compress_body(ENCODER.dump_json(value))


class Parts:
    def __init__(self, keep: float = PARTS_KEEP, budget: int = PARTS_BYTES) -> None:
        self.keep = keep
        self.budget = budget
        self.items: OrderedDict[str, tuple[float, list[bytes]]] = OrderedDict()

    def size(self) -> int:
        return sum(len(p) for _, parts in self.items.values() for p in parts)

    def clean(self, now: float) -> None:
        for token in [t for t, (expires, _) in self.items.items() if expires < now]:
            del self.items[token]
        while self.items and self.size() > self.budget:
            self.items.popitem(last=False)

    def put(self, parts: list[bytes], now: float | None = None) -> str:
        now = time.monotonic() if now is None else now
        self.clean(now)
        token = secrets.token_hex(8)
        self.items[token] = (now + self.keep, parts)
        return token

    def get(self, token: str, index: int, now: float | None = None) -> bytes | None:
        self.clean(time.monotonic() if now is None else now)
        found = self.items.get(token)
        if found is None or not 0 <= index < len(found[1]):
            return None
        if index == len(found[1]) - 1:
            del self.items[token]
        return found[1][index]


class ReadsServerMixin:
    def max_payload(self) -> int:
        return getattr(self.nc, "max_payload", 0) or DEFAULT_MAX_PAYLOAD

    async def read_reply(self, payload: dict[str, Any]) -> bytes:
        name = str(payload.get("view") or "")
        args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
        try:
            body = await self.view(name, args)
        except ViewError as exc:
            return encode_part({"ok": False, "status": exc.status, "error": exc.message})
        except (KeyError, TypeError, ValueError) as exc:
            return encode_part({"ok": False, "status": 400, "error": str(exc) or type(exc).__name__})
        data = await asyncio.to_thread(json_body, body)
        parts = split_body(data, self.max_payload() - PART_ROOM)
        token = self.parts.put(parts[1:]) if len(parts) > 1 else None
        return encode_part({"ok": True, "parts": len(parts), "id": token}, parts[0])

    def part_reply(self, payload: dict[str, Any]) -> bytes:
        try:
            index = int(payload.get("part"))
        except (TypeError, ValueError):
            index = -1
        found = self.parts.get(str(payload.get("id") or ""), index - 1)
        if found is None:
            return encode_part({"ok": False, "status": 410, "error": "That reply part is gone; ask again."})
        return encode_part({"ok": True}, found)

    async def send_read_reply(self, message, reply: bytes, what: str) -> None:
        try:
            await message.respond(reply)
        except Exception as exc:
            log.error("Couldn't send the %s reply (%d bytes): %s", what, len(reply), str(exc) or type(exc).__name__)

    async def serve_reads(self) -> None:
        gate = asyncio.Semaphore(READS_AT_ONCE)
        tasks: set[asyncio.Task] = set()

        def spawn(work) -> None:
            task = asyncio.create_task(work)
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        async def candles_work(message) -> None:
            async with gate:
                try:
                    reply = await answer(
                        await self.ready(), self.redis, decode(message.data), self.max_payload()
                    )
                except Exception as exc:
                    log.exception("History candle read failed")
                    reply = encode_reply({"ok": False, "error": f"The read failed ({type(exc).__name__})."})
                await self.send_read_reply(message, reply, "candle read")

        async def continuous_work(message) -> None:
            async with gate:
                try:
                    reply = await answer_continuous(
                        await self.ready(), decode(message.data), self.max_payload(), self.redis
                    )
                except Exception as exc:
                    log.exception("Continuous futures read failed")
                    reply = continuous_reply(
                        {"ok": False, "error": f"The read failed ({type(exc).__name__})."}
                    )
                await self.send_read_reply(message, reply, "continuous futures")

        async def daily_work(message) -> None:
            async with gate:
                try:
                    reply = await answer_daily(await self.ready(), decode(message.data))
                except Exception as exc:
                    log.exception("Daily candle read failed")
                    reply = encode_daily({"ok": False, "error": f"The read failed ({type(exc).__name__})."})
                await self.send_read_reply(message, reply, "daily candle read")

        async def read_work(message) -> None:
            async with gate:
                try:
                    reply = await self.read_reply(decode(message.data))
                except Exception as exc:
                    log.exception("History read failed")
                    reply = encode_part(
                        {"ok": False, "status": 500, "error": f"The read failed ({type(exc).__name__})."}
                    )
                await self.send_read_reply(message, reply, "history read")

        async def on_part(message) -> None:
            try:
                reply = self.part_reply(decode(message.data))
            except Exception as exc:
                reply = encode_part({"ok": False, "status": 500, "error": type(exc).__name__})
            await self.send_read_reply(message, reply, "read part")

        async def on_delete(message) -> None:
            try:
                reply = await self.delete(decode(message.data))
            except Exception as exc:
                log.exception("Deleting stored history failed")
                reply = {"ok": False, "status": 500, "error": f"The delete failed ({type(exc).__name__})."}
            await self.send_read_reply(message, encode(reply), "delete")

        async def on_candles(message) -> None:
            spawn(candles_work(message))

        async def on_continuous(message) -> None:
            spawn(continuous_work(message))

        async def on_daily(message) -> None:
            spawn(daily_work(message))

        async def on_read(message) -> None:
            spawn(read_work(message))

        await self.nc.subscribe(HISTORY_CANDLES, cb=on_candles)
        await self.nc.subscribe(HISTORY_CONTINUOUS, cb=on_continuous)
        await self.nc.subscribe(HISTORY_DAILY, cb=on_daily)
        await self.nc.subscribe(HISTORY_READ, cb=require(on_read))
        await self.nc.subscribe(HISTORY_READ_PART, cb=require(on_part))
        await self.nc.subscribe(HISTORY_DELETE, cb=require(on_delete))
