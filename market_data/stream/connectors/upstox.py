from __future__ import annotations

import json
import logging
import os
import uuid

import httpx

from core.marketdata.ticks import Tick, paise

from . import protowire as pw
from .base import DERIVATIVES, INDICES, AccountAccess, FeedRejected, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.upstox")

API = "https://api.upstox.com"
AUTHORIZE = "/v3/feed/market-data-feed/authorize"
CHUNK = 500
MODE = "full"

LIVE_FEED = 1
MARKET_INFO = 2


Entry = tuple[str, bool, bool, int]
QUANTITY_IN_UNITS = frozenset({"MCX_FO"})


def _price(value: float | None) -> int | None:
    return paise(value) if value is not None and value > 0 else None


def _ltpc(data) -> tuple[float | None, int | None, int | None]:
    ltp = ltt = ltq = None
    for number, wire, value in pw.fields(data):
        if number == 1 and wire == pw.FIXED64:
            ltp = pw.double(value)
        elif number == 2 and wire == pw.VARINT:
            ltt = pw.signed(value)
        elif number == 3 and wire == pw.VARINT:
            ltq = pw.signed(value)
    return ltp, ltt, ltq


def _best(data) -> tuple[int | None, int | None, int | None, int | None]:
    for number, wire, quote in pw.fields(data):
        if number != 1 or wire != pw.BYTES:
            continue
        bid_qty = ask_qty = None
        bid = ask = None
        for n, w, value in pw.fields(quote):
            if n == 1 and w == pw.VARINT:
                bid_qty = pw.signed(value)
            elif n == 2 and w == pw.FIXED64:
                bid = _price(pw.double(value))
            elif n == 3 and w == pw.VARINT:
                ask_qty = pw.signed(value)
            elif n == 4 and w == pw.FIXED64:
                ask = _price(pw.double(value))
        return (
            bid,
            bid_qty if bid is not None and bid_qty is not None and bid_qty >= 0 else None,
            ask,
            ask_qty if ask is not None and ask_qty is not None and ask_qty >= 0 else None,
        )
    return None, None, None, None


def _tick(key: str, ltpc, sent: int | None, source: str, recv_ms: int) -> Tick | None:
    ltp, ltt, ltq = _ltpc(ltpc)
    price = _price(ltp)
    if price is None:
        return None
    return Tick(key, sent, ltt if ltt and ltt > 0 else None, recv_ms, price, ltq, source=source)


def _market(key: str, data, sent: int | None, source: str, recv_ms: int, derivative: bool) -> Tick | None:
    ltpc = level = None
    atp = oi = None
    volume = None
    for number, wire, value in pw.fields(data):
        if number == 1 and wire == pw.BYTES:
            ltpc = value
        elif number == 2 and wire == pw.BYTES:
            level = value
        elif number == 5 and wire == pw.FIXED64:
            atp = pw.double(value)
        elif number == 6 and wire == pw.VARINT:
            volume = pw.signed(value)
        elif number == 7 and wire == pw.FIXED64:
            oi = pw.double(value)
    if ltpc is None:
        return None
    tick = _tick(key, ltpc, sent, source, recv_ms)
    if tick is None:
        return None
    tick.volume = 0 if volume is None else (volume if volume >= 0 else None)
    tick.atp = _price(atp)
    if derivative and oi is not None and oi >= 0:
        tick.oi = round(oi)
    if level is not None:
        tick.bid, tick.bid_qty, tick.ask, tick.ask_qty = _best(level)
    return tick


def _feed(key: str, data, sent: int | None, source: str, recv_ms: int, index: bool, derivative: bool):
    for number, wire, value in pw.fields(data):
        if wire != pw.BYTES:
            continue
        if number == 1:
            return _tick(key, value, sent, source, recv_ms)
        if number == 2:
            for inner, inner_wire, full in pw.fields(value):
                if inner_wire != pw.BYTES:
                    continue
                if inner == 1:
                    tick = _market(key, full, sent, source, recv_ms, derivative)
                elif inner == 2:
                    tick = next(
                        (
                            _tick(key, v, sent, source, recv_ms)
                            for n, w, v in pw.fields(full)
                            if n == 1 and w == pw.BYTES
                        ),
                        None,
                    )
                else:
                    continue
                if tick is not None and index:
                    tick.ltt = tick.ltq = tick.volume = None
                return tick
    return None


def parse_response(
    message: bytes, keys: dict[str, Entry], source: str, recv_ms: int
) -> tuple[int, list[Tick]]:
    kind = 0
    sent = None
    feeds = []
    for number, wire, value in pw.fields(message):
        if number == 1 and wire == pw.VARINT:
            kind = value
        elif number == 2 and wire == pw.BYTES:
            feeds.append(value)
        elif number == 3 and wire == pw.VARINT:
            sent = pw.signed(value) or None
    out = []
    for entry in feeds:
        name = data = None
        for number, wire, value in pw.fields(entry):
            if number == 1 and wire == pw.BYTES:
                name = bytes(value).decode("utf-8", "replace")
            elif number == 2 and wire == pw.BYTES:
                data = value
        found = keys.get(name) if name is not None else None
        if found is None or data is None:
            continue
        key, index, derivative, lot = found
        tick = _feed(key, data, sent, source, recv_ms, index, derivative)
        if tick is not None:
            if lot > 1 and tick.ltq:
                tick.ltq = round(tick.ltq / lot)
            out.append(tick)
    return kind, out


def market_status(message: bytes) -> dict[str, int]:
    out: dict[str, int] = {}
    for number, wire, value in pw.fields(message):
        if number != 4 or wire != pw.BYTES:
            continue
        for n, w, entry in pw.fields(value):
            if n != 1 or w != pw.BYTES:
                continue
            segment, status = "", 0
            for en, ew, ev in pw.fields(entry):
                if en == 1 and ew == pw.BYTES:
                    segment = bytes(ev).decode("utf-8", "replace")
                elif en == 2 and ew == pw.VARINT:
                    status = ev
            if segment:
                out[segment] = status
    return out


def request(method: str, keys: list[str]) -> bytes:
    data: dict = {"instrumentKeys": keys}
    if method != "unsub":
        data = {"mode": MODE, **data}
    payload = {"guid": uuid.uuid4().hex[:20], "method": method, "data": data}
    return json.dumps(payload, separators=(",", ":")).encode()


class UpstoxConnector(WebSocketConnector):
    broker = "upstox"
    per_connection = 1000
    quiet_ping = True

    def __init__(self, *args, transport: httpx.AsyncBaseTransport | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.keys: dict[str, Entry] = {}
        self.transport = transport

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("UPSTOX_WS_URL") or ""

    async def endpoint(self, access: AccountAccess) -> str:
        fixed = self.url(access)
        if fixed:
            return fixed
        base = os.environ.get("UPSTOX_API_URL") or API
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15.0) as client:
                response = await client.get(
                    f"{base}{AUTHORIZE}",
                    headers={"Authorization": f"Bearer {access.access_token}", "Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise ConnectionError(f"Upstox feed authorisation failed ({type(exc).__name__})") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 401:
            raise FeedRejected("Upstox refused the session for the market feed; log in again.", auth=True)
        data = body.get("data") if isinstance(body, dict) else None
        uri = (
            data.get("authorized_redirect_uri") or data.get("authorizedRedirectUri")
            if isinstance(data, dict)
            else None
        )
        if not response.is_success or not isinstance(uri, str) or not uri.startswith("wss://"):
            errors = body.get("errors") if isinstance(body, dict) else None
            reason = ""
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                reason = f": {errors[0].get('errorCode', '')} {errors[0].get('message', '')}".rstrip()
            raise FeedRejected(
                f"Upstox didn't authorise the market feed (HTTP {response.status_code}{reason})"[:300]
            )
        return uri

    def _names(self, items: list[Subscription], keep: bool) -> list[str]:
        out = []
        for item in items:
            name = item.token
            if "|" not in name:
                log.warning("%s: %r isn't an Upstox instrument key (%s)", self.name, name, item.key)
                continue
            segment = item.key.partition(":")[0]
            if keep:
                lot = max(int(item.lot_size or 1), 1) if segment in QUANTITY_IN_UNITS else 1
                self.keys[name] = (item.key, segment in INDICES, segment in DERIVATIVES, lot)
            else:
                self.keys.pop(name, None)
            out.append(name)
        return out

    def subscribe_messages(self, items: list[Subscription]) -> list[bytes]:
        names = self._names(items, True)
        return [request("sub", names[n : n + CHUNK]) for n in range(0, len(names), CHUNK)]

    def unsubscribe_messages(self, items: list[Subscription]) -> list[bytes]:
        names = self._names(items, False)
        return [request("unsub", names[n : n + CHUNK]) for n in range(0, len(names), CHUNK)]

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        kind, ticks = parse_response(message, self.keys, self.source, recv_ms)
        if kind == MARKET_INFO:
            log.info("%s: Upstox market status %s", self.name, market_status(message))
        return ticks

    def on_text(self, message: str) -> None:
        self.error = f"Upstox: {message[:280]}"
        log.warning("%s: %s", self.name, self.error)

    def is_auth_failure(self, exc: BaseException) -> bool:
        if isinstance(exc, FeedRejected):
            return exc.auth
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) == 401
