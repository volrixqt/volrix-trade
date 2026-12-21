from __future__ import annotations

import json
import logging
import os
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from core.marketdata.ticks import Tick, TickBatch, split_key

from .base import SMALL_FRAME, AccountAccess, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.delta")

URL = "wss://public-socket.india.delta.exchange"
INDEX_SEGMENT = "DELTA_INDEX"
TRADES = "trades"
TICKER = "ticker"
SPOT = "spot_price"
CHUNK = 200
BURST = 5_000


def cents(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return int((number * 100).to_integral_value())


def whole(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return int(number.to_integral_value()) if number.is_finite() else None


def millis(value: Any) -> int | None:
    if not isinstance(value, int | float) or value <= 0:
        return None
    return int(value) // 1000


def _item(value: list | None, index: int) -> Any:
    return value[index] if isinstance(value, list) and len(value) > index else None


class DeltaConnector(WebSocketConnector):
    broker = "delta"
    max_frame = SMALL_FRAME
    per_connection = 1500
    text_frames = True
    quiet_ping = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.symbols: dict[str, str] = {}
        self.volume: dict[str, int] = {}
        self.last: dict[str, int] = {}
        self.oi: dict[str, int] = {}
        self.oi_at: dict[str, int] = {}
        self.based: dict[str, int] = {}
        self.refused: list[str] = []
        self.access = self.public

    async def public(self, account_id: int, refresh: bool = False) -> AccountAccess:
        return AccountAccess(account_id, self.broker, {}, "")

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("DELTA_WS_URL") or URL

    async def on_connect(self, ws, access: AccountAccess) -> None:
        self.oi.clear()
        self.oi_at.clear()
        await ws.send(json.dumps({"type": "enable_heartbeat"}))

    @staticmethod
    def channels(items: list[Subscription]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for item in items:
            if split_key(item.key)[0] == INDEX_SEGMENT:
                out.setdefault(SPOT, []).append(item.symbol)
            else:
                out.setdefault(TRADES, []).append(item.symbol)
                out.setdefault(TICKER, []).append(item.symbol)
        return out

    def _messages(self, kind: str, items: list[Subscription]) -> list[str]:
        out = []
        for n in range(0, len(items), CHUNK):
            chunk = self.channels(items[n : n + CHUNK])
            payload = {"channels": [{"name": name, "symbols": symbols} for name, symbols in chunk.items()]}
            out.append(json.dumps({"type": kind, "payload": payload}, separators=(",", ":")))
        return out

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        for item in items:
            self.symbols[item.symbol] = item.key
        return self._messages("subscribe", items)

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        for item in items:
            self.symbols.pop(item.symbol, None)
            self.volume.pop(item.key, None)
            self.last.pop(item.key, None)
            self.oi.pop(item.key, None)
            self.oi_at.pop(item.key, None)
            self.based.pop(item.key, None)
        return self._messages("unsubscribe", items)

    def parse(self, message: bytes | str, recv_ms: int) -> list[Tick]:
        return self.parse_many([(message, recv_ms)], self.epoch)

    def parse_many(self, messages: list[tuple[bytes | str, int]], epoch: int) -> list[Tick]:
        trades: list[tuple[int, int, str, int, int]] = []
        quotes: list[tuple[int, int, Tick]] = []
        order = 0
        for message, recv_ms in messages:
            try:
                data = json.loads(message)
            except ValueError:
                log.info("%s: %s", self.name, str(message)[:300])
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get("type")
            if kind == TRADES:
                found = self._trade(data, recv_ms)
                if found is not None:
                    trades.append((found[0], -order, *found[1:]))
            elif kind == TICKER:
                tick = self._ticker(data, recv_ms)
                if tick is not None:
                    quotes.append(((tick.ts or recv_ms) * 1000, order, tick))
            elif kind == SPOT:
                tick = self._spot(data, recv_ms)
                if tick is not None:
                    quotes.append(((tick.ts or recv_ms) * 1000, order, tick))
            else:
                self.on_message(data)
            order += 1
        if not trades and not quotes:
            return []
        merged: list[tuple[int, int, Tick | None, tuple | None]] = [
            (at, n, tick, None) for at, n, tick in quotes
        ]
        merged += [(row[0], row[1], None, row) for row in trades]
        merged.sort(key=lambda row: (row[0], row[1]))
        out: list[Tick] = []
        for _, _, tick, trade in merged:
            if tick is not None:
                self._settle(tick, epoch)
                out.append(tick)
            else:
                out.extend(self._traded(trade, epoch))
        return out

    def _trade(self, data: dict, recv_ms: int) -> tuple[int, int, str, int, int] | None:
        key = self.symbols.get(data.get("sy"))
        price = cents(data.get("p"))
        size = whole(data.get("s"))
        micros = data.get("t") or data.get("ts")
        if not isinstance(micros, int) or micros <= 0:
            micros = recv_ms * 1000
        if key is None or price is None or size is None or size <= 0:
            return None
        return micros, recv_ms, key, price, size

    def _traded(self, trade: tuple, epoch: int) -> list[Tick]:
        micros, _, recv_ms, key, price, size = trade
        at = micros // 1000
        before = self.volume.get(key, 0)
        oi = self.oi.get(key) if at >= self.oi_at.get(key, 0) else None
        out = []
        if self.based.get(key) != epoch:
            self.based[key] = epoch
            out.append(
                Tick(
                    key,
                    at,
                    at,
                    recv_ms,
                    price,
                    None,
                    before,
                    oi=oi,
                    source=self.source,
                    seq=micros,
                )
            )
        volume = self.volume[key] = before + size
        self.last[key] = price
        out.append(Tick(key, at, at, recv_ms, price, size, volume, oi=oi, source=self.source, seq=micros))
        return out

    def _settle(self, tick: Tick, epoch: int) -> None:
        if tick.volume is None:
            return
        key = tick.key
        tick.volume = self.volume.get(key, 0)
        tick.ltp = self.last.get(key, tick.ltp)
        at = tick.ts or tick.recv_ts
        if at >= self.oi_at.get(key, 0):
            if tick.oi is None:
                tick.oi = self.oi.get(key)
            else:
                self.oi[key] = tick.oi
                self.oi_at[key] = at
        self.based[key] = epoch

    def _ticker(self, data: dict, recv_ms: int) -> Tick | None:
        rows = data.get("d")
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
        if row is None:
            return None
        key = self.symbols.get(row.get("s") or data.get("sy"))
        if key is None:
            return None
        oi = whole(_item(row.get("oi"), 0))
        if oi is not None and oi < 0:
            oi = None
        price = self.last.get(key)
        if price is None:
            price = cents(_item(row.get("ohlc"), 3))
            if not price:
                return None
        quote = row.get("q")
        tick = Tick(
            key,
            millis(data.get("ts")),
            None,
            recv_ms,
            price,
            None,
            self.volume.get(key, 0),
            oi=oi,
            bid=cents(_item(quote, 2)),
            ask=cents(_item(quote, 0)),
            bid_qty=whole(_item(quote, 3)),
            ask_qty=whole(_item(quote, 1)),
            source=self.source,
        )
        if tick.bid is None:
            tick.bid_qty = None
        if tick.ask is None:
            tick.ask_qty = None
        return tick

    def _spot(self, data: dict, recv_ms: int) -> Tick | None:
        key = self.symbols.get(data.get("sy"))
        price = cents(data.get("p"))
        if key is None or price is None or price <= 0:
            return None
        return Tick(key, millis(data.get("ts")), None, recv_ms, price, source=self.source)

    def on_message(self, data: dict) -> None:
        kind = data.get("type")
        if kind in ("heartbeat", "pong"):
            return
        if kind == "subscriptions":
            refused = [
                f"{c.get('name')}: {c.get('error')}"
                for c in data.get("channels") or []
                if isinstance(c, dict) and c.get("error")
            ]
            if refused:
                self.refused = refused[:20]
                self.error = "; ".join(refused)[:300]
                log.warning("%s: Delta refused %s", self.name, self.error)
            return
        if kind == "error" or data.get("error"):
            self.error = str(data.get("message") or data.get("error") or data)[:300]
            log.warning("%s: Delta error: %s", self.name, self.error)
            return
        log.info("%s: Delta %s: %s", self.name, kind or "message", str(data)[:300])

    async def _parse_loop(self) -> None:
        raw = self.raw
        while True:
            items = [await raw.get()]
            while not raw.empty() and len(items) < BURST:
                items.append(raw.get_nowait())
            try:
                epoch = self.epoch
                messages = [(m, r) for m, r, e in items if e == epoch]
                self.discarded_frames += len(items) - len(messages)
                if messages:
                    await self._emit(messages, epoch, len(messages))
            finally:
                for _ in items:
                    raw.task_done()

    async def _emit(self, messages: list[tuple[bytes | str, int]], epoch: int, frames: int) -> None:
        try:
            ticks = self.parse_many(messages, epoch)
        except Exception:
            log.exception("%s: couldn't parse %d frames", self.name, len(messages))
            return
        if not ticks:
            return
        if not self.options.open_interest:
            for tick in ticks:
                tick.oi = None
        self.frames += frames
        self.ticks += len(ticks)
        self.last_tick_at = time.monotonic()
        self.sink.put(TickBatch(self.name, self.account_id, epoch, ticks))
        if self.room_for is not None and not self.stopping:
            await self.room_for()
