from __future__ import annotations

import json
import logging
import os
import struct
from urllib.parse import urlencode

from core.marketdata.ticks import Tick

from .base import AccountAccess, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.kite")

URL = "wss://ws.kite.trade"
CHUNK = 500
MODE_FULL = "full"

INDICES = 9
DIVISORS = {3: 10_000_000, 6: 10_000}

COUNT = struct.Struct(">H")
TOKEN_LTP = struct.Struct(">Ii")
QUOTE = struct.Struct(">IiIiI")
FULL_EXTRA = struct.Struct(">II")
EXCHANGE_TS = struct.Struct(">I")
DEPTH = struct.Struct(">ii")

LTP_SIZE = 8
INDEX_QUOTE_SIZE = 28
INDEX_FULL_SIZE = 32
QUOTE_SIZE = 44
FULL_SIZE = 184


def _price(raw: int, divisor: int) -> int:
    return raw if divisor == 100 else round(raw * 100 / divisor)


def _side(data, offset: int, divisor: int) -> tuple[int | None, int | None]:
    qty, price = DEPTH.unpack_from(data, offset)
    if price <= 0:
        return None, None
    return _price(price, divisor), qty if qty >= 0 else None


def parse_packet(data, start: int, size: int, key: str, source: str, recv_ms: int) -> Tick | None:
    token, ltp = TOKEN_LTP.unpack_from(data, start)
    segment = token & 0xFF
    divisor = DIVISORS.get(segment, 100)
    if size == LTP_SIZE:
        return Tick(key, None, None, recv_ms, _price(ltp, divisor), source=source)
    if segment == INDICES:
        ts = None
        if size >= INDEX_FULL_SIZE:
            (stamp,) = EXCHANGE_TS.unpack_from(data, start + 28)
            ts = stamp * 1000 if stamp else None
        if size < INDEX_QUOTE_SIZE:
            return None
        return Tick(key, ts, None, recv_ms, _price(ltp, divisor), source=source)
    if size < QUOTE_SIZE:
        return None
    _, _, ltq, atp, volume = QUOTE.unpack_from(data, start)
    tick = Tick(
        key,
        None,
        None,
        recv_ms,
        _price(ltp, divisor),
        ltq,
        volume,
        _price(atp, divisor),
        source=source,
    )
    if size >= FULL_SIZE:
        ltt, oi = FULL_EXTRA.unpack_from(data, start + 44)
        (stamp,) = EXCHANGE_TS.unpack_from(data, start + 60)
        tick.ltt = ltt * 1000 if ltt else None
        tick.oi = oi
        tick.ts = stamp * 1000 if stamp else None
        tick.bid, tick.bid_qty = _side(data, start + 64, divisor)
        tick.ask, tick.ask_qty = _side(data, start + 124, divisor)
    return tick


def parse_frame(message: bytes, tokens: dict[int, str], source: str, recv_ms: int) -> list[Tick]:
    if len(message) < 2:
        return []
    data = memoryview(message)
    (count,) = COUNT.unpack_from(data, 0)
    offset = 2
    out = []
    for _ in range(count):
        if offset + 2 > len(data):
            break
        (size,) = COUNT.unpack_from(data, offset)
        start = offset + 2
        offset = start + size
        if size < LTP_SIZE or offset > len(data):
            break
        (token,) = EXCHANGE_TS.unpack_from(data, start)
        key = tokens.get(token)
        if key is None:
            continue
        tick = parse_packet(data, start, size, key, source, recv_ms)
        if tick is not None:
            out.append(tick)
    return out


class KiteConnector(WebSocketConnector):
    broker = "kite"
    per_connection = 3000

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.tokens: dict[int, str] = {}

    def url(self, access: AccountAccess) -> str:
        base = os.environ.get("KITE_WS_URL") or URL
        query = urlencode(
            {"api_key": access.credentials.get("api_key", ""), "access_token": access.access_token}
        )
        return f"{base}?{query}"

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        tokens = []
        for item in items:
            token = int(item.token)
            self.tokens[token] = item.key
            tokens.append(token)
        out = []
        for n in range(0, len(tokens), CHUNK):
            chunk = tokens[n : n + CHUNK]
            out.append(json.dumps({"a": "subscribe", "v": chunk}))
            out.append(json.dumps({"a": "mode", "v": [MODE_FULL, chunk]}))
        return out

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        tokens = []
        for item in items:
            token = int(item.token)
            self.tokens.pop(token, None)
            tokens.append(token)
        return [
            json.dumps({"a": "unsubscribe", "v": tokens[n : n + CHUNK]}) for n in range(0, len(tokens), CHUNK)
        ]

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        return parse_frame(message, self.tokens, self.source, recv_ms)

    def on_text(self, message: str) -> None:
        try:
            data = json.loads(message)
        except ValueError:
            log.info("%s: %s", self.name, message[:300])
            return
        kind = data.get("type") if isinstance(data, dict) else None
        if kind == "order":
            return
        if kind == "error":
            self.error = str(data.get("data"))[:300]
            log.warning("%s: Kite error: %s", self.name, self.error)
            return
        log.info(
            "%s: Kite %s: %s", self.name, kind or "message", str(data.get("data") if kind else data)[:300]
        )

    def is_auth_failure(self, exc: BaseException) -> bool:
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)
