from __future__ import annotations

import json
import logging
import os
import struct

from core.marketdata.ticks import Tick

from .base import SMALL_FRAME, AccountAccess, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.angelone")

URL = "wss://smartapisocket.angelone.in/smart-stream"
CHUNK = 500
HEARTBEAT = "ping"

SUBSCRIBE = 1
UNSUBSCRIBE = 0
MODE_LTP = 1
MODE_QUOTE = 2
MODE_SNAP = 3

EXCHANGE_TYPES = {
    "NSE_EQ": 1,
    "NSE_INDEX": 1,
    "NSE_FO": 2,
    "BSE_EQ": 3,
    "BSE_INDEX": 3,
    "BSE_FO": 4,
    "MCX_FO": 5,
}
CDE_FO = 13
DIVISORS = {CDE_FO: 10_000_000}

INDEX = 0
CASH = 1
DERIVATIVE = 2
OI_IN_UNITS = {"MCX_FO"}
KINDS = {"NSE_INDEX": INDEX, "BSE_INDEX": INDEX, "NSE_EQ": CASH, "BSE_EQ": CASH}

HEAD = struct.Struct("<BB25sqqq")
QUOTE = struct.Struct("<qqq")
SNAP = struct.Struct("<qq")
LEVEL = struct.Struct("<Hqqh")

LTP_SIZE = 51
QUOTE_SIZE = 123
SNAP_SIZE = 379
SIZES = {MODE_LTP: LTP_SIZE, MODE_QUOTE: QUOTE_SIZE, MODE_SNAP: SNAP_SIZE}
BEST_BUY = 147
BEST_SELL = 247
BUY = 1


Entry = tuple[str, int, int]


class FeedTokenMissing(ConnectionError):
    pass


def _oi_lot(segment: str, item: Subscription) -> int:
    if segment not in OI_IN_UNITS:
        return 1
    try:
        return max(int(getattr(item, "lot_size", 0) or 0), 1)
    except (TypeError, ValueError):
        return 1


def _price(raw: int, divisor: int) -> int:
    return raw if divisor == 100 else round(raw * 100 / divisor)


def _ms(stamp: int) -> int | None:
    if stamp <= 0:
        return None
    return stamp * 1000 if stamp < 100_000_000_000 else stamp


def _best(data, divisor: int) -> tuple[tuple[int | None, int | None], tuple[int | None, int | None]]:
    bid = ask = (None, None)
    for offset in (BEST_BUY, BEST_SELL):
        flag, qty, price, orders = LEVEL.unpack_from(data, offset)
        if price <= 0:
            continue
        side = (_price(price, divisor), qty if qty >= 0 and orders > 0 else None)
        if flag == BUY:
            bid = side
        else:
            ask = side
    return bid, ask


def parse_packet(
    data: bytes, tokens: dict[tuple[int, bytes], Entry], source: str, recv_ms: int
) -> Tick | None:
    size = len(data)
    if size < LTP_SIZE:
        return None
    mode, exchange, raw, _, stamp, ltp = HEAD.unpack_from(data, 0)
    if size < SIZES.get(mode, size + 1):
        return None
    entry = tokens.get((exchange, raw.split(b"\0", 1)[0]))
    if entry is None:
        return None
    key, kind, lot = entry
    divisor = DIVISORS.get(exchange, 100)
    tick = Tick(key, _ms(stamp), None, recv_ms, _price(ltp, divisor), source=source)
    if kind == INDEX or mode == MODE_LTP:
        return tick
    ltq, atp, volume = QUOTE.unpack_from(data, LTP_SIZE)
    tick.ltq = ltq
    tick.atp = _price(atp, divisor)
    tick.volume = volume
    if mode == MODE_SNAP:
        ltt, oi = SNAP.unpack_from(data, QUOTE_SIZE)
        tick.ltt = _ms(ltt)
        tick.oi = (oi // lot if lot > 1 else oi) if kind == DERIVATIVE else None
        (tick.bid, tick.bid_qty), (tick.ask, tick.ask_qty) = _best(data, divisor)
    return tick


class AngelOneConnector(WebSocketConnector):
    broker = "angelone"
    max_frame = SMALL_FRAME
    per_connection = 1000
    heartbeat_seconds = 10.0
    ws_ping_interval = None

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.tokens: dict[tuple[int, bytes], Entry] = {}

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("ANGELONE_WS_URL") or URL

    def headers(self, access: AccountAccess) -> dict[str, str]:
        feed = access.extra.get("feed_token")
        if not feed:
            raise FeedTokenMissing("The Angel One session has no feed token. Log in to the account again.")
        return {
            "Authorization": f"Bearer {access.access_token}",
            "x-api-key": access.credentials.get("api_key", ""),
            "x-client-code": access.client_id or access.credentials.get("client_code", ""),
            "x-feed-token": feed,
        }

    def heartbeat_message(self) -> str:
        return HEARTBEAT

    def _grouped(self, items: list[Subscription], keep: bool) -> dict[int, list[str]]:
        groups: dict[int, list[str]] = {}
        for item in items:
            segment = item.key.partition(":")[0]
            exchange = EXCHANGE_TYPES.get(segment)
            if exchange is None:
                log.warning("%s: Angel One can't stream %s", self.name, item.key)
                continue
            ident = (exchange, item.token.encode())
            if keep:
                self.tokens[ident] = (item.key, KINDS.get(segment, DERIVATIVE), _oi_lot(segment, item))
            else:
                self.tokens.pop(ident, None)
            groups.setdefault(exchange, []).append(item.token)
        return groups

    def _messages(self, action: int, groups: dict[int, list[str]]) -> list[str]:
        out = []
        for exchange, tokens in groups.items():
            for n in range(0, len(tokens), CHUNK):
                request = {
                    "correlationID": f"vx{'s' if action == SUBSCRIBE else 'u'}{exchange:02d}{n // CHUNK:05d}",
                    "action": action,
                    "params": {
                        "mode": MODE_SNAP,
                        "tokenList": [{"exchangeType": exchange, "tokens": tokens[n : n + CHUNK]}],
                    },
                }
                out.append(json.dumps(request))
        return out

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages(SUBSCRIBE, self._grouped(items, True))

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages(UNSUBSCRIBE, self._grouped(items, False))

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        tick = parse_packet(message, self.tokens, self.source, recv_ms)
        return [] if tick is None else [tick]

    def on_text(self, message: str) -> None:
        if message == "pong":
            return
        try:
            data = json.loads(message)
        except ValueError:
            log.info("%s: Angel One: %s", self.name, message[:300])
            return
        if isinstance(data, dict) and (data.get("errorCode") or data.get("errorMessage")):
            self.error = f"{data.get('errorCode') or 'error'}: {data.get('errorMessage') or ''}"[:300]
            log.warning("%s: Angel One error (%s): %s", self.name, data.get("correlationID"), self.error)
            return
        log.info("%s: Angel One message: %s", self.name, str(data)[:300])

    def is_auth_failure(self, exc: BaseException) -> bool:
        if isinstance(exc, FeedTokenMissing):
            return True
        response = getattr(exc, "response", None)
        if getattr(response, "status_code", None) not in (401, 403):
            return False
        reason = getattr(response, "headers", {}).get("x-error-message")
        if reason:
            self.error = f"Angel One refused the connection: {reason}"[:300]
        return True
