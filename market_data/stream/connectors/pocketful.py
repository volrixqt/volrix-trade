from __future__ import annotations

import json
import logging
import os
import struct
from urllib.parse import urlencode

from brokers.shared.capabilities import INDEX_CODES
from core.marketdata.ticks import Tick

from .base import DERIVATIVES, INDICES, AccountAccess, Subscription, WebSocketConnector, seconds_ms

log = logging.getLogger("volrix.stream.pocketful")

URL = "wss://algo.pocketful.in/ws/v1/feeds"
CHUNK = 100
MODE = "marketdata"
HEARTBEAT = json.dumps({"a": "h", "v": [], "m": ""}, separators=(",", ":"))

EXCHANGE_CODES = {
    "NSE_EQ": 1,
    "NSE_INDEX": 1,
    "NSE_FO": 2,
    "MCX_FO": 4,
    "BSE_EQ": 6,
    "BSE_INDEX": 6,
    "BSE_FO": 7,
}
TRADE_TIME_SEGMENT = "MCX_FO:"

DETAILED = 1
DETAILED_PACKET = struct.Struct(">bbI8I2Q12I")
DETAILED_SIZE = DETAILED_PACKET.size
STALE_STAMP_MS = 60_000

Entry = tuple[str, bool, bool]


def instrument(item: Subscription) -> tuple[int, int] | None:
    segment = item.key.partition(":")[0]
    code = EXCHANGE_CODES.get(segment)
    if code is None:
        return None
    index = INDEX_CODES.get("pocketful", {}).get(item.key)
    token = index[2] if index is not None else item.token
    try:
        return code, int(token)
    except (TypeError, ValueError):
        return None


def _side(price: int, qty: int) -> tuple[int | None, int | None]:
    return (price, qty) if price > 0 else (None, None)


def parse_packet(data: bytes, keys: dict[tuple[int, int], Entry], source: str, recv_ms: int) -> Tick | None:
    if len(data) < DETAILED_SIZE or data[0] != DETAILED:
        return None
    (
        _,
        exchange,
        token,
        ltp,
        ltt,
        ltq,
        volume,
        bid,
        bid_qty,
        ask,
        ask_qty,
        _buy_qty,
        _sell_qty,
        atp,
        stamp,
        *_ohlc,
    ) = DETAILED_PACKET.unpack_from(data, 0)
    entry = keys.get((exchange, token))
    if entry is None or ltp <= 0:
        return None
    key, index, derivative = entry
    at = seconds_ms(stamp)
    if at is not None and recv_ms - at > STALE_STAMP_MS:
        at = None
    tick = Tick(key, at, None, recv_ms, ltp, source=source)
    if index:
        return tick
    tick.ltt = seconds_ms(ltt)
    tick.ltq = ltq
    tick.volume = volume
    tick.atp = atp if atp > 0 else None
    if derivative:
        (tick.oi,) = struct.unpack_from(">I", data, 94)
    tick.bid, tick.bid_qty = _side(bid, bid_qty)
    tick.ask, tick.ask_qty = _side(ask, ask_qty)
    return tick


class PocketfulConnector(WebSocketConnector):
    broker = "pocketful"
    per_connection = 1000
    heartbeat_seconds = 8.0
    quiet_ping = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.keys: dict[tuple[int, int], Entry] = {}
        self.volumes: dict[str, int] = {}

    def url(self, access: AccountAccess) -> str:
        base = os.environ.get("POCKETFUL_WS_URL") or URL
        login = access.client_id or access.credentials.get("client_id", "")
        return f"{base}?{urlencode({'login_id': login, 'access_token': access.access_token})}"

    def heartbeat_message(self) -> str:
        return HEARTBEAT

    def _pairs(self, items: list[Subscription], keep: bool) -> list[list[int]]:
        out = []
        for item in items:
            found = instrument(item)
            if found is None:
                log.warning("%s: Pocketful can't stream %s", self.name, item.key)
                continue
            segment = item.key.partition(":")[0]
            if keep:
                self.keys[found] = (item.key, segment in INDICES, segment in DERIVATIVES)
            else:
                self.keys.pop(found, None)
            out.append(list(found))
        return out

    @staticmethod
    def _messages(action: str, pairs: list[list[int]]) -> list[str]:
        return [
            json.dumps({"a": action, "v": pairs[n : n + CHUNK], "m": MODE}, separators=(",", ":"))
            for n in range(0, len(pairs), CHUNK)
        ]

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("subscribe", self._pairs(items, True))

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("unsubscribe", self._pairs(items, False))

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        tick = parse_packet(message, self.keys, self.source, recv_ms)
        if tick is None:
            return []
        if tick.key.startswith(TRADE_TIME_SEGMENT):
            last = self.volumes.get(tick.key)
            if tick.ts is not None and tick.ts == tick.ltt and last is not None and tick.volume == last:
                tick.ts = recv_ms
            if tick.volume is not None:
                self.volumes[tick.key] = tick.volume
        return [tick]

    def on_text(self, message: str) -> None:
        text = message.strip()
        if not text:
            return
        try:
            data = json.loads(text)
        except ValueError:
            log.info("%s: Pocketful: %s", self.name, text[:300])
            return
        if isinstance(data, dict):
            if data.get("a") == "h":
                return
            reason = data.get("error") or data.get("message") or data.get("msg")
            status = str(data.get("status") or "").lower()
            if reason and status not in ("ok", "success"):
                self.error = f"Pocketful: {reason}"[:300]
                log.warning("%s: %s", self.name, self.error)
                return
        log.info("%s: Pocketful message: %s", self.name, text[:300])

    def is_auth_failure(self, exc: BaseException) -> bool:
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)
