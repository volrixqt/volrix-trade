from __future__ import annotations

import json
import logging
import os
import struct
from urllib.parse import urlencode

from core.marketdata.ticks import Tick

from .base import DERIVATIVES, INDICES, AccountAccess, Subscription, WebSocketConnector, seconds_ms

log = logging.getLogger("volrix.stream.arrow")

URL = "wss://ds.arrow.trade"
CHUNK = 100
MODE = "full"
HEARTBEAT = "PONG"

LTP_SIZE = 13
LTPC_SIZE = 17
QUOTE_SIZE = 93
FULL_LEGACY_SIZE = 241
FULL_SIZE = 249
AUCTION_TAIL = 16
BASE_SIZES = {LTP_SIZE, LTPC_SIZE, QUOTE_SIZE, FULL_LEGACY_SIZE, FULL_SIZE}
AUCTION_SIZES = {size + AUCTION_TAIL: size for size in (LTP_SIZE, LTPC_SIZE, QUOTE_SIZE, FULL_SIZE)}
DEPTH_AT = {FULL_SIZE: 109, FULL_LEGACY_SIZE: 101}
LEVEL_SIZE = 14
LEVELS = 5

HEAD = struct.Struct(">ii")
QUOTE = struct.Struct(">ii")
VOLUME = struct.Struct(">qii")
OI = struct.Struct(">q")
LEVEL = struct.Struct(">qiH")


Entry = tuple[str, bool, bool]


def base_size(size: int) -> int | None:
    if size in BASE_SIZES:
        return size
    return AUCTION_SIZES.get(size)


def _side(data, offset: int) -> tuple[int | None, int | None]:
    qty, price, _ = LEVEL.unpack_from(data, offset)
    if price <= 0:
        return None, None
    return price, qty if qty >= 0 else None


def parse_packet(data: bytes, tokens: dict[int, Entry], source: str, recv_ms: int) -> Tick | None:
    base = base_size(len(data))
    if base is None:
        return None
    token, ltp = HEAD.unpack_from(data, 0)
    entry = tokens.get(token)
    if entry is None or ltp <= 0:
        return None
    key, index, derivative = entry
    if base < QUOTE_SIZE:
        return Tick(key, None, None, recv_ms, ltp, source=source)
    volume, ltt, stamp = VOLUME.unpack_from(data, 53)
    tick = Tick(key, seconds_ms(stamp), None, recv_ms, ltp, source=source)
    if index:
        return tick
    ltq, atp = QUOTE.unpack_from(data, 13)
    tick.ltt = seconds_ms(ltt)
    tick.ltq = ltq if ltq >= 0 else None
    tick.volume = volume if volume >= 0 else None
    tick.atp = atp if atp > 0 else None
    if derivative:
        (oi,) = OI.unpack_from(data, 69)
        tick.oi = oi if oi >= 0 else None
    depth = DEPTH_AT.get(base)
    if depth is not None:
        tick.bid, tick.bid_qty = _side(data, depth)
        tick.ask, tick.ask_qty = _side(data, depth + LEVELS * LEVEL_SIZE)
    return tick


class ArrowConnector(WebSocketConnector):
    broker = "arrow"
    per_connection = 1000
    heartbeat_seconds = 3.0
    ws_ping_interval = None

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.tokens: dict[int, Entry] = {}

    def url(self, access: AccountAccess) -> str:
        base = os.environ.get("ARROW_WS_URL") or URL
        query = urlencode({"appID": access.credentials.get("app_id", ""), "token": access.access_token})
        return f"{base}?{query}"

    def heartbeat_message(self) -> str:
        return HEARTBEAT

    def _tokens(self, items: list[Subscription], keep: bool) -> list[int]:
        out = []
        for item in items:
            try:
                token = int(item.token)
            except ValueError:
                log.warning("%s: Arrow token %r of %s isn't a number", self.name, item.token, item.key)
                continue
            segment = item.key.partition(":")[0]
            if keep:
                self.tokens[token] = (item.key, segment in INDICES, segment in DERIVATIVES)
            else:
                self.tokens.pop(token, None)
            out.append(token)
        return out

    @staticmethod
    def _messages(code: str, tokens: list[int]) -> list[str]:
        return [
            json.dumps({"code": code, "mode": MODE, MODE: tokens[n : n + CHUNK]}, separators=(",", ":"))
            for n in range(0, len(tokens), CHUNK)
        ]

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("sub", self._tokens(items, True))

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("unsub", self._tokens(items, False))

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        if len(message) < LTP_SIZE:
            return []
        tick = parse_packet(message, self.tokens, self.source, recv_ms)
        if tick is None and base_size(len(message)) is None:
            log.debug("%s: Arrow packet of %d bytes", self.name, len(message))
        return [] if tick is None else [tick]

    def on_text(self, message: str) -> None:
        text = message.strip()
        if not text or text.upper() in ("PING", "PONG"):
            return
        try:
            data = json.loads(text)
        except ValueError:
            log.info("%s: Arrow: %s", self.name, text[:300])
            return
        if isinstance(data, dict):
            reason = data.get("error") or data.get("message") or data.get("msg")
            status = str(data.get("status") or data.get("s") or "").lower()
            if reason and status not in ("ok", "success"):
                self.error = f"Arrow: {reason}"[:300]
                log.warning("%s: %s", self.name, self.error)
                return
        log.info("%s: Arrow message: %s", self.name, text[:300])

    def is_auth_failure(self, exc: BaseException) -> bool:
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)
