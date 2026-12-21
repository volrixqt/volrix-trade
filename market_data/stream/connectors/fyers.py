from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import struct
import time
from dataclasses import dataclass, field

import httpx

from core.marketdata.ticks import Tick

from .base import AccountAccess, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.fyers")

URL = "wss://socket.fyers.in/hsm/v1-5/prod"
INDEX_MAP_URL = "https://public.fyers.in/sym_details/index_hsm_mapping.json"
INDEX_MAP_TTL = 12 * 3600
SOURCE = "PythonSDK-3.3.0"
CHANNEL = 11
CHUNK = 100
MISSING = -2147483648
PING = b"\x00\x01\x0b"
REPLY_TIMEOUT = 10.0
OLDEST = 946_684_800

AUTH = 1
SUBSCRIBE = 4
UNSUBSCRIBE = 5
DATA = 6
MODE = 12
CUSTOM = 51
SNAPSHOT = 83
UPDATE = 85
LITE = 76
FULL_MODE = 70
OK = b"K"

SEGMENTS = {
    "NSE_EQ": "nse_cm",
    "BSE_EQ": "bse_cm",
    "NSE_FO": "nse_fo",
    "BSE_FO": "bse_fo",
    "MCX_FO": "mcx_fo",
    "NSE_INDEX": "nse_cm",
    "BSE_INDEX": "bse_cm",
}
INDICES = {"NSE_INDEX", "BSE_INDEX"}

SCRIP_FIELDS = tuple("ltp v ltt fdtm bq bs bp sp ltq tbq tsq ap oi lo h yh yl lcl ucl op c".split())
INDEX_FIELDS = ("iv", "ic", "tvalue", "highPrice", "lowPrice", "openingPrice", "yh", "yl")

INDEX_NAMES = {
    "NSE:NIFTY50-INDEX": "Nifty 50",
    "NSE:NIFTYBANK-INDEX": "Nifty Bank",
    "NSE:FINNIFTY-INDEX": "Nifty Fin Service",
    "NSE:MIDCPNIFTY-INDEX": "NIFTY MID SELECT",
    "NSE:NIFTYNXT50-INDEX": "Nifty Next 50",
    "NSE:INDIAVIX-INDEX": "India VIX",
    "BSE:SENSEX-INDEX": "SENSEX",
    "BSE:BANKEX-INDEX": "BANKEX",
    "BSE:SNSX50-INDEX": "SNSX50",
}

HEAD = struct.Struct(">HB")
LENGTH = struct.Struct(">H")
DATA_HEAD = struct.Struct(">IH")
SNAPSHOT_TAIL = struct.Struct(">HB")
VALUE = struct.Struct(">i")

_index_cache: dict[str, object] = {"names": {}, "at": 0.0}


class LoginRejected(ConnectionError):
    pass


def message(kind: int, *fields: tuple[int, bytes]) -> bytes:
    body = bytes([kind, len(fields)]) + b"".join(
        bytes([fid]) + LENGTH.pack(len(value)) + value for fid, value in fields
    )
    return LENGTH.pack(len(body)) + body


def login_message(token: str, source: str = SOURCE) -> bytes:
    return message(AUTH, (1, token.encode()), (2, b"P"), (3, b"\x01"), (4, source.encode()))


def mode_message() -> bytes:
    return message(MODE, (1, struct.pack(">Q", 1 << CHANNEL)), (2, bytes([FULL_MODE])))


def topics_message(kind: int, topics: list[str]) -> bytes:
    names = [t.encode() for t in topics]
    data = LENGTH.pack(len(names)) + b"".join(bytes([len(n)]) + n for n in names)
    return message(kind, (1, data), (2, bytes([CHANNEL])))


def read_fields(data, start: int, end: int) -> dict[int, bytes]:
    out: dict[int, bytes] = {}
    if start + 4 > end:
        return out
    offset = start + 4
    for _ in range(data[start + 3]):
        if offset + 3 > end:
            break
        fid = data[offset]
        (size,) = LENGTH.unpack_from(data, offset + 1)
        offset += 3
        if offset + size > end:
            break
        out[fid] = bytes(data[offset : offset + size])
        offset += size
    return out


def jwt_claims(token: str) -> dict:
    try:
        payload = token.split(":", 1)[-1].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "==="))
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


def login_token(access: AccountAccess) -> str:
    claims = jwt_claims(access.access_token)
    if not claims.get("hsm_key"):
        raise LoginRejected("The FYERS access token has no data-socket key; log in again.")
    if claims.get("exp", 0) < time.time():
        raise LoginRejected("The FYERS session has expired; log in again.")
    app_id = access.credentials.get("app_id", "")
    return (
        f"{app_id}:{access.access_token}"
        if app_id and ":" not in access.access_token
        else access.access_token
    )


def custom_message(fields: dict[int, bytes]) -> tuple[int, str]:
    code = fields.get(1, b"")
    return (
        VALUE.unpack(code)[0] if len(code) == 4 else 0,
        fields.get(2, b"").decode("utf-8", "replace"),
    )


def layout(schema: bytes | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    try:
        data = json.loads(schema or b"")
        names = {f["fid"]: f["fld"] for f in data["fields"]}
        scrip = tuple(names[fid] for fid in data["scrip"])
        index = tuple(names[fid] for fid in data["index"])
    except (ValueError, KeyError, TypeError):
        return SCRIP_FIELDS, INDEX_FIELDS
    if not {"ltp", "v", "ltt", "ap"} <= set(scrip) or "iv" not in index:
        return SCRIP_FIELDS, INDEX_FIELDS
    return scrip, index


async def load_index_names(url: str = INDEX_MAP_URL) -> dict[str, str]:
    if _index_cache["names"] and time.time() - float(_index_cache["at"]) < INDEX_MAP_TTL:
        return _index_cache["names"]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            names = response.json()
        if not isinstance(names, dict) or not names:
            raise ValueError("empty index mapping")
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("FYERS index name mapping unavailable (%s); using the built-in names", type(exc).__name__)
        return _index_cache["names"] or INDEX_NAMES
    _index_cache["names"] = {str(k): str(v) for k, v in names.items()}
    _index_cache["at"] = time.time()
    return _index_cache["names"]


def topic_for(item: Subscription, names: dict[str, str]) -> str | None:
    segment, _, token = item.key.partition(":")
    exchange = SEGMENTS.get(segment)
    if exchange is None or not token:
        return None
    if segment not in INDICES:
        return f"sf|{exchange}|{token}"
    name = names.get(item.symbol) or INDEX_NAMES.get(item.symbol)
    if name is None and item.symbol:
        name = item.symbol.split(":", 1)[-1].removesuffix("-INDEX")
    return f"if|{exchange}|{name}" if name else None


def _seconds(value: int | None) -> int | None:
    return value * 1000 if value is not None and value >= OLDEST else None


@dataclass(slots=True)
class TopicState:
    key: str
    index: bool
    values: list[int | None] = field(default_factory=list)
    factor: int = 100

    def merge(self, values) -> None:
        if len(self.values) < len(values):
            self.values.extend([None] * (len(values) - len(self.values)))
        for n, value in enumerate(values):
            if value != MISSING:
                self.values[n] = value

    def price(self, value: int | None) -> int | None:
        if value is None:
            return None
        return value if self.factor == 100 else round(value * 100 / self.factor)


class Feed:
    def __init__(self) -> None:
        self.names: dict[str, str] = dict(INDEX_NAMES)
        self.keys: dict[str, str] = {}
        self.states: dict[int, TopicState] = {}
        self.scrip = {name: n for n, name in enumerate(SCRIP_FIELDS)}
        self.index = {name: n for n, name in enumerate(INDEX_FIELDS)}

    def reset(self) -> None:
        self.states.clear()

    def set_layout(self, schema: bytes | None) -> None:
        scrip, index = layout(schema)
        self.scrip = {name: n for n, name in enumerate(scrip)}
        self.index = {name: n for n, name in enumerate(index)}

    def add(self, item: Subscription) -> str | None:
        topic = topic_for(item, self.names)
        if topic is not None:
            self.keys[topic] = item.key
        return topic

    def remove(self, item: Subscription) -> str | None:
        return self.remove_many([item])[0]

    def remove_many(self, items: list[Subscription]) -> list[str | None]:
        gone = {item.key for item in items}
        topics = {}
        for topic, key in list(self.keys.items()):
            if key in gone:
                topics[key] = topic
                del self.keys[topic]
        self.states = {tid: s for tid, s in self.states.items() if s.key not in gone}
        return [topics.get(item.key) or topic_for(item, self.names) for item in items]

    def _get(self, state: TopicState, layout: dict[str, int], name: str) -> int | None:
        n = layout.get(name)
        return state.values[n] if n is not None and n < len(state.values) else None

    def tick(self, state: TopicState, source: str, recv_ms: int) -> Tick | None:
        if state.index:
            ltp = state.price(self._get(state, self.index, "iv"))
            if ltp is None:
                return None
            return Tick(
                state.key, _seconds(self._get(state, self.index, "tvalue")), None, recv_ms, ltp, source=source
            )
        get = self._get
        ltp = state.price(get(state, self.scrip, "ltp"))
        if ltp is None:
            return None
        tick = Tick(
            state.key,
            _seconds(get(state, self.scrip, "fdtm")),
            _seconds(get(state, self.scrip, "ltt")),
            recv_ms,
            ltp,
            get(state, self.scrip, "ltq"),
            get(state, self.scrip, "v"),
            state.price(get(state, self.scrip, "ap")),
            get(state, self.scrip, "oi"),
            source=source,
        )
        for side, price_name, qty_name in (("bid", "bp", "bq"), ("ask", "sp", "bs")):
            price = get(state, self.scrip, price_name)
            if price is not None and price > 0:
                qty = get(state, self.scrip, qty_name)
                setattr(tick, side, state.price(price))
                setattr(tick, f"{side}_qty", qty if qty is not None and qty >= 0 else None)
        return tick

    def parse_data(self, data, start: int, end: int, source: str, recv_ms: int) -> list[Tick]:
        out: list[Tick] = []
        if start + 9 > end:
            return out
        _, count = DATA_HEAD.unpack_from(data, start + 3)
        offset = start + 9
        for _ in range(count):
            if offset + 3 > end:
                break
            kind = data[offset]
            (tid,) = LENGTH.unpack_from(data, offset + 1)
            offset += 3
            if kind == SNAPSHOT:
                offset, state = self._snapshot(data, offset, end)
                if offset < 0:
                    break
                if state is None:
                    self.states.pop(tid, None)
                    continue
                self.states[tid] = state
            elif kind in (UPDATE, LITE):
                n = 1
                if kind == UPDATE:
                    if offset + 1 > end:
                        break
                    n = data[offset]
                    offset += 1
                if offset + 4 * n > end:
                    break
                values = struct.unpack_from(f">{n}i", data, offset)
                offset += 4 * n
                state = self.states.get(tid)
                if state is None:
                    continue
                state.merge(values)
            else:
                log.debug("unknown FYERS feed item type %d", kind)
                break
            tick = self.tick(state, source, recv_ms)
            if tick is not None:
                out.append(tick)
        return out

    def _snapshot(self, data, offset: int, end: int) -> tuple[int, TopicState | None]:
        if offset + 1 > end:
            return -1, None
        size = data[offset]
        offset += 1
        if offset + size + 1 > end:
            return -1, None
        topic = bytes(data[offset : offset + size]).decode("utf-8", "replace")
        offset += size
        n = data[offset]
        offset += 1
        if offset + 4 * n + 2 > end:
            return -1, None
        values = struct.unpack_from(f">{n}i", data, offset)
        offset += 4 * n
        (tail,) = LENGTH.unpack_from(data, offset)
        offset += 2
        if tail < 3 or offset + tail > end:
            return -1, None
        multiplier, precision = SNAPSHOT_TAIL.unpack_from(data, offset)
        offset += tail
        key = self.keys.get(topic)
        if key is None:
            return offset, None
        state = TopicState(key, topic.startswith("if|"), factor=(10**precision) * max(multiplier, 1))
        state.merge(values)
        return offset, state


class FyersConnector(WebSocketConnector):
    broker = "fyers"
    per_connection = 5000
    exclusive_socket = True
    heartbeat_seconds = 10.0
    quiet_ping = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.feed = Feed()

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("FYERS_WS_URL") or URL

    def heartbeat_message(self) -> bytes:
        return PING

    async def on_connect(self, ws, access: AccountAccess) -> None:
        token = login_token(access)
        self.feed.names = {**INDEX_NAMES, **await load_index_names()}
        self.feed.reset()
        await ws.send(login_message(token))
        fields = await self._reply(ws, AUTH)
        if fields.get(1) != OK:
            reason = fields.get(1, b"").decode("utf-8", "replace") or "no reason given"
            raise LoginRejected(f"FYERS rejected the data-socket login ({reason}).")
        self.feed.set_layout(fields.get(3))
        await ws.send(mode_message())
        fields = await self._reply(ws, MODE)
        if fields.get(1) != OK:
            raise ConnectionError(
                f"FYERS refused full mode ({fields.get(1, b'').decode('utf-8', 'replace')})."
            )

    async def _reply(self, ws, kind: int) -> dict[int, bytes]:
        deadline = time.monotonic() + REPLY_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError(f"FYERS didn't answer the data-socket request {kind}.")
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                continue
            if isinstance(frame, str) or len(frame) < 4:
                continue
            fields = read_fields(frame, 0, len(frame))
            if frame[2] == kind:
                return fields
            if frame[2] == CUSTOM:
                self._custom(fields)

    def subscribe_messages(self, items: list[Subscription]) -> list[bytes]:
        topics = []
        for item in items:
            topic = self.feed.add(item)
            if topic is None:
                log.warning("%s: no FYERS topic for %s", self.name, item.key)
            else:
                topics.append(topic)
        return [topics_message(SUBSCRIBE, topics[n : n + CHUNK]) for n in range(0, len(topics), CHUNK)]

    def unsubscribe_messages(self, items: list[Subscription]) -> list[bytes]:
        topics = [t for t in self.feed.remove_many(items) if t is not None]
        return [topics_message(UNSUBSCRIBE, topics[n : n + CHUNK]) for n in range(0, len(topics), CHUNK)]

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        data = memoryview(message)
        out: list[Tick] = []
        offset = 0
        while offset + 3 <= len(data):
            (size, kind) = HEAD.unpack_from(data, offset)
            end = offset + 2 + size
            if end > len(data):
                break
            if kind == DATA:
                out.extend(self.feed.parse_data(data, offset, end, self.source, recv_ms))
            elif kind in (SUBSCRIBE, UNSUBSCRIBE, MODE, AUTH):
                self._reply_status(kind, read_fields(data, offset, end))
            elif kind == CUSTOM:
                self._custom(read_fields(data, offset, end))
            else:
                log.debug("%s: FYERS message type %d", self.name, kind)
            offset = end
        return out

    def _reply_status(self, kind: int, fields: dict[int, bytes]) -> None:
        status = fields.get(1, b"")
        if status == OK:
            return
        what = {SUBSCRIBE: "a subscription", UNSUBSCRIBE: "an unsubscription", MODE: "full mode"}.get(
            kind, "login"
        )
        self.error = f"FYERS refused {what}: {status.decode('utf-8', 'replace') or 'no reason given'}"[:300]
        log.warning("%s: %s", self.name, self.error)

    def _custom(self, fields: dict[int, bytes]) -> None:
        code, text = custom_message(fields)
        self.error = f"FYERS {code}: {text}"[:300]
        log.warning("%s: %s", self.name, self.error)

    def is_auth_failure(self, exc: BaseException) -> bool:
        if isinstance(exc, LoginRejected):
            return True
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)
