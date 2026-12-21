from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import time

import httpx

from brokers.shared.capabilities import INDEX_CODES
from core.marketdata.ticks import Tick

from .base import (
    DERIVATIVES,
    INDICES,
    AccountAccess,
    ConnectorHealth,
    Subscription,
    WebSocketConnector,
    seconds_ms,
)

log = logging.getLogger("volrix.stream.kotak")

URL = "wss://sfeed.kotaksecurities.com/apifeed"
CONFIG_URL = "https://lapi.kotaksecurities.com/5config/config"
CONFIG_TTL = 6 * 3600
CHUNK = 100
REPLY_TIMEOUT = 12.0

SOURCE = "NEOTRADEAPI"
PLATFORM = "Web"
VERSION = "1.2.3"
SDK_VERSION = 2
SDK_DATE = "2026-08-07T09:41:17.667Z"

AUTH_OK = (1117, 1119)
AUTH_FAILED = 1120
SUBSCRIBE_ACK = 1109

MSG_MARKET_STATUS = 105
MSG_CAS_CHANGE = 104
MSG_INDEX = 7207
MSG_PICTURE = 7208
MINI = 1
PICTURE_LEVELS = (2, 4, 8, 16)

EXCHANGE_IDS = {"nse_cm": 1, "nse_fo": 2, "cde_fo": 3, "bse_cm": 4, "bse_fo": 6, "bse_cd": 7, "mcx_fo": 9}
DEFAULT_DIVIDER = 100

SEGMENTS = {
    "NSE_EQ": "nse_cm",
    "NSE_FO": "nse_fo",
    "BSE_EQ": "bse_cm",
    "BSE_FO": "bse_fo",
    "MCX_FO": "mcx_fo",
    "NSE_INDEX": "nse_cm",
    "BSE_INDEX": "bse_cm",
}

U16 = struct.Struct("<H")
HEADER = struct.Struct("<HHbBBBB")
HEADER_SIZE = HEADER.size
PICTURE = struct.Struct("<IqqqqqIIIIIqI")
OI = struct.Struct("<I")
PICTURE_SIZE = 144
DEPTH_ROW = struct.Struct("<qii")
MINI_BODY = struct.Struct("<IqIqIiiIBI")
INDEX_BODY = struct.Struct("<IiiiiiQiiidBi21s")

_config_cache: dict[str, tuple[float, str]] = {}

Entry = tuple[str, bool]


class AuthRejected(ConnectionError):
    pass


def split_batch(frame) -> list[memoryview]:
    data = memoryview(frame)
    packets = []
    offset = 0
    while offset + 2 <= len(data):
        (size,) = U16.unpack_from(data, offset)
        if size < HEADER_SIZE or offset + size > len(data):
            break
        packets.append(data[offset : offset + size])
        offset += size
    return packets


def _price(raw: int, divider: int) -> int | None:
    if raw <= 0:
        return None
    return raw if divider == 100 else round(raw * 100 / divider)


def scrip(item: Subscription) -> tuple[str, str, bool] | None:
    segment = item.key.partition(":")[0]
    index = INDEX_CODES.get("kotak", {}).get(item.key)
    if index is not None:
        return index[0], str(index[2]), True
    exchange = SEGMENTS.get(segment)
    if exchange is None or segment in INDICES:
        return None
    return (item.exchange or exchange).lower(), str(item.token), False


def feed_endpoint(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value.startswith("https://"):
        return "wss://" + value.removeprefix("https://")
    if value.startswith("http://"):
        return "ws://" + value.removeprefix("http://")
    if value.startswith(("wss://", "ws://")):
        return value
    return f"wss://{value}"


async def configured_endpoint(center: str, transport=None) -> str | None:
    cached = _config_cache.get(center)
    if cached and time.time() - cached[0] < CONFIG_TTL:
        return cached[1]
    try:
        async with httpx.AsyncClient(transport=transport, timeout=10.0) as client:
            response = await client.get(
                os.environ.get("KOTAK_FEED_CONFIG_URL") or CONFIG_URL,
                params={"appVersion": VERSION, "platform": "api", "environment": "prod"},
            )
            response.raise_for_status()
            configs = (response.json().get("data") or {}).get("configs") or {}
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        log.warning("Kotak feed configuration unavailable (%s)", type(exc).__name__)
        return None
    source = configs.get(f"{center}_broadcast_source")
    if not isinstance(source, str) or source == "hs":
        return None
    found = configs.get(f"{center}_{source}_broadcast_endpoint")
    url = feed_endpoint(found) if isinstance(found, str) else None
    if url:
        _config_cache[center] = (time.time(), url)
    return url


class Feed:
    def __init__(self) -> None:
        self.dividers: dict[int, int] = {}
        self.ids: dict[str, int] = dict(EXCHANGE_IDS)
        self.scrips: dict[tuple[int, int], Entry] = {}
        self.by_token: dict[int, list[tuple[str, Entry]]] = {}
        self.placed: dict[str, tuple[str, int]] = {}
        self.known: frozenset[int] = frozenset(self.ids.values())
        self.indices: dict[tuple[str, str], str] = {}

    def set_exchanges(self, exchanges) -> None:
        self.dividers.clear()
        if not isinstance(exchanges, dict):
            return
        for name, info in exchanges.items():
            if not isinstance(info, dict):
                continue
            try:
                value = int(info.get("value"))
            except (TypeError, ValueError):
                continue
            self.ids[str(name).lower()] = value
            try:
                divider = int(info.get("divider") or DEFAULT_DIVIDER)
            except (TypeError, ValueError):
                divider = DEFAULT_DIVIDER
            self.dividers[value] = divider if divider > 0 else DEFAULT_DIVIDER
        self.reindex()

    def reindex(self) -> None:
        entries = [(segment, int(token), entry) for (segment, token, entry) in self._all()]
        self.known = frozenset(self.ids.values())
        self.scrips.clear()
        self.by_token.clear()
        self.placed.clear()
        for segment, token, entry in entries:
            self._place(segment, token, entry)

    def _all(self):
        for token, rows in self.by_token.items():
            for segment, entry in rows:
                yield segment, token, entry

    def _place(self, segment: str, token: int, entry: Entry) -> None:
        exchange = self.ids.get(segment)
        if exchange is not None:
            self.scrips[(exchange, token)] = entry
        self.by_token.setdefault(token, []).append((segment, entry))
        self.placed[entry[0]] = (segment, token)

    def add(self, segment: str, token: str, key: str, derivative: bool) -> None:
        self.remove_key(key)
        self._place(segment, int(token), (key, derivative))

    def remove_key(self, key: str) -> None:
        found = self.placed.pop(key, None)
        if found is None:
            return
        segment, token = found
        rows = [(s, e) for s, e in self.by_token.get(token, []) if e[0] != key]
        if rows:
            self.by_token[token] = rows
        else:
            self.by_token.pop(token, None)
        exchange = self.ids.get(segment)
        if exchange is not None and self.scrips.get((exchange, token), ("",))[0] == key:
            del self.scrips[(exchange, token)]

    def lookup(self, exchange: int, token: int) -> Entry | None:
        entry = self.scrips.get((exchange, token))
        if entry is not None or exchange in self.known:
            return entry
        rows = self.by_token.get(token)
        return rows[0][1] if rows and len(rows) == 1 else None

    def divider(self, exchange: int) -> int:
        return self.dividers.get(exchange, DEFAULT_DIVIDER)

    def parse(self, frame, source: str, recv_ms: int) -> list[Tick]:
        out = []
        for packet in split_batch(frame):
            tick = self.packet(packet, source, recv_ms)
            if tick is not None:
                out.append(tick)
        return out

    def packet(self, data, source: str, recv_ms: int) -> Tick | None:
        size, code, exchange, level, _, _, _ = HEADER.unpack_from(data, 0)
        divider = self.divider(exchange)
        if code == MSG_INDEX:
            return self.index(data, exchange, divider, source, recv_ms)
        if code in (MSG_MARKET_STATUS, MSG_CAS_CHANGE):
            return None
        if level == MINI:
            return self.mini(data, exchange, divider, source, recv_ms)
        if level in PICTURE_LEVELS:
            return self.picture(data, exchange, divider, source, recv_ms)
        return None

    def picture(self, data, exchange: int, divider: int, source: str, recv_ms: int) -> Tick | None:
        if len(data) < PICTURE_SIZE:
            return None
        token, _buy, _sell, volume, ltt, updated, _o, _c, _h, _l, ltp, ltq, atp = PICTURE.unpack_from(
            data, HEADER_SIZE
        )
        entry = self.lookup(exchange, token)
        price = _price(ltp, divider)
        if entry is None or price is None:
            return None
        key, derivative = entry
        stamp = seconds_ms(updated)
        tick = Tick(
            key, min(stamp, recv_ms) if stamp else None, seconds_ms(ltt), recv_ms, price, source=source
        )
        tick.ltq = ltq if ltq >= 0 else None
        tick.volume = volume if volume >= 0 else None
        tick.atp = _price(atp, divider)
        if derivative:
            (tick.oi,) = OI.unpack_from(data, 103)
        rows = (len(data) - PICTURE_SIZE) // DEPTH_ROW.size
        if rows >= 2:
            half = rows // 2
            tick.bid, tick.bid_qty = self._side(data, PICTURE_SIZE, divider)
            tick.ask, tick.ask_qty = self._side(data, PICTURE_SIZE + half * DEPTH_ROW.size, divider)
        return tick

    @staticmethod
    def _side(data, offset: int, divider: int) -> tuple[int | None, int | None]:
        qty, price, _ = DEPTH_ROW.unpack_from(data, offset)
        price = _price(price, divider)
        if price is None:
            return None, None
        return price, qty if qty >= 0 else None

    def mini(self, data, exchange: int, divider: int, source: str, recv_ms: int) -> Tick | None:
        if len(data) < HEADER_SIZE + MINI_BODY.size:
            return None
        token, ltt, ltp, ltq, *_ = MINI_BODY.unpack_from(data, HEADER_SIZE)
        entry = self.lookup(exchange, token)
        price = _price(ltp, divider)
        if entry is None or price is None:
            return None
        return Tick(entry[0], None, seconds_ms(ltt), recv_ms, price, ltq if ltq >= 0 else None, source=source)

    def index(self, data, exchange: int, divider: int, source: str, recv_ms: int) -> Tick | None:
        if len(data) < HEADER_SIZE + INDEX_BODY.size:
            return None
        _, _, _, _, _, value, ltt, *_rest, raw = INDEX_BODY.unpack_from(data, HEADER_SIZE)
        name = bytes(raw).split(b"\0", 1)[0].decode("utf-8", "replace").strip().lower()
        segment = next((s for s, i in self.ids.items() if i == exchange), "")
        key = self.indices.get((segment, name))
        price = _price(value, divider)
        if key is None or price is None:
            return None
        return Tick(key, seconds_ms(ltt), None, recv_ms, price, source=source)


class KotakConnector(WebSocketConnector):
    broker = "kotak"
    per_connection = 3000
    quiet_ping = True

    def __init__(self, *args, transport: httpx.AsyncBaseTransport | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.feed = Feed()
        self.transport = transport
        self.symbols = 0

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("KOTAK_WS_URL") or ""

    async def endpoint(self, access: AccountAccess) -> str:
        fixed = self.url(access)
        if fixed:
            return fixed
        center = access.extra.get("data_center")
        if center:
            found = await configured_endpoint(center, self.transport)
            if found:
                return found
        return feed_endpoint(access.extra.get("feed_url") or "") or URL

    @staticmethod
    def auth_frame(access: AccountAccess) -> str:
        user = (access.credentials.get("ucc") or access.client_id or "").strip()
        sid = access.extra.get("sid")
        if not user or not sid:
            raise AuthRejected("The Kotak Neo session has no sid or client code; log in again.")
        return json.dumps(
            {
                "user": user,
                "auth": sid,
                "format": "native_batch",
                "source": SOURCE,
                "platform": PLATFORM,
                "version": VERSION,
                "sdk_version": SDK_VERSION,
                "sdk_date": SDK_DATE,
                "conn_req_time": int(time.time() * 1000),
                "sessionValidation": False,
            },
            separators=(",", ":"),
        )

    async def on_connect(self, ws, access: AccountAccess) -> None:
        await ws.send(self.auth_frame(access))
        deadline = time.monotonic() + REPLY_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AuthRejected("Kotak Neo's feed didn't answer the login; log in to the account again.")
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                continue
            if not isinstance(frame, str):
                continue
            try:
                data = json.loads(frame)
            except ValueError:
                continue
            code = data.get("message_code") if isinstance(data, dict) else None
            if code in AUTH_OK:
                if data.get("format") == "native_fallback":
                    raise ConnectionError("Kotak Neo's feed offered an unsupported format (native_fallback).")
                self.feed.set_exchanges(data.get("exchanges"))
                return
            if code == AUTH_FAILED:
                reason = data.get("message") or data.get("msg") or "login refused"
                raise AuthRejected(f"Kotak Neo's feed refused the login: {reason}"[:300])

    def _grouped(self, items: list[Subscription], keep: bool) -> tuple[list[str], list[str]]:
        scrips, indices = [], []
        for item in items:
            found = scrip(item)
            if found is None:
                log.warning("%s: Kotak Neo can't stream %s", self.name, item.key)
                continue
            segment, token, index = found
            if index:
                name = (segment, token.lower())
                if keep:
                    self.feed.indices[name] = item.key
                else:
                    self.feed.indices.pop(name, None)
                indices.append(f"{segment}|{token}")
                continue
            try:
                int(token)
            except ValueError:
                log.warning("%s: Kotak Neo token %r of %s isn't a number", self.name, token, item.key)
                continue
            if keep:
                self.feed.add(segment, token, item.key, item.key.partition(":")[0] in DERIVATIVES)
            else:
                self.feed.remove_key(item.key)
            scrips.append(f"{segment}|{token}")
        return scrips, indices

    @staticmethod
    def _messages(event: str, tokens: list[str], ack: bool) -> list[str]:
        out = []
        for n in range(0, len(tokens), CHUNK):
            body = {"event": event, "inputtoken": ",".join(tokens[n : n + CHUNK])}
            if ack:
                body["ack_symbol"] = True
            out.append(json.dumps(body, separators=(",", ":")))
        return out

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        scrips, indices = self._grouped(items, True)
        return self._messages("subscribeScrips", scrips, True) + self._messages(
            "subscribeIndices", indices, True
        )

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        scrips, indices = self._grouped(items, False)
        return self._messages("unsubscribeScrips", scrips, False) + self._messages(
            "unsubscribeIndices", indices, False
        )

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        return self.feed.parse(message, self.source, recv_ms)

    def on_text(self, message: str) -> None:
        try:
            data = json.loads(message)
        except ValueError:
            log.info("%s: Kotak Neo: %s", self.name, message[:300])
            return
        code = data.get("message_code") if isinstance(data, dict) else None
        if code == SUBSCRIBE_ACK:
            symbols = data.get("trading_symbols") or data.get("data") or {}
            self.symbols += len(symbols) if isinstance(symbols, dict) else 0
            return
        if code in AUTH_OK:
            self.feed.set_exchanges(data.get("exchanges"))
            return
        if isinstance(data, dict) and (data.get("message") or data.get("error") or code == AUTH_FAILED):
            self.error = f"Kotak Neo {code or ''}: {data.get('message') or data.get('error') or ''}".strip()[
                :300
            ]
            log.warning("%s: %s", self.name, self.error)
            return
        log.info("%s: Kotak Neo message: %s", self.name, message[:300])

    def is_auth_failure(self, exc: BaseException) -> bool:
        if isinstance(exc, AuthRejected):
            return True
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)

    def health(self) -> ConnectorHealth:
        health = super().health()
        health.extra.update(acknowledged=self.symbols)
        return health
