from __future__ import annotations

import json
import logging
import os

import httpx

from brokers.shared.capabilities import INDEX_CODES
from core.marketdata.ticks import Tick

from . import protowire as pw
from .base import (
    DERIVATIVES,
    INDICES,
    AccountAccess,
    ConnectorHealth,
    FeedRejected,
    Subscription,
    WebSocketConnector,
)

log = logging.getLogger("volrix.stream.nubra")

API = "https://api.nubra.io"
URL = "wss://api.nubra.io/apibatch/ws"
CHUNK = 100
DEPTH = 1
NS_PER_MS = 1_000_000
SESSION_STATUSES = (401, 440)

ORDERBOOK = "BatchWebSocketOrderbookMessage"
INDEX = "BatchWebSocketIndexMessage"

QUANTITY_IN_UNITS = frozenset({"MCX_FO"})
EXCHANGES = {"NSE_EQ": "NSE", "NSE_FO": "NSE", "BSE_EQ": "BSE", "BSE_FO": "BSE", "MCX_FO": "MCX"}

Book = tuple[str, int, bool]
Named = tuple[str, bool]


def _ms(ns: int | None) -> int | None:
    return ns // NS_PER_MS if ns and ns > 0 else None


def _lots(qty: int | None, lot: int) -> int | None:
    if qty is None or qty < 0:
        return None
    return round(qty / lot) if lot > 1 else qty


ROW_VARINTS = {2: 0, 5: 1, 6: 2, 7: 3, 8: 4}
ROW_SIDES = {3: 5, 4: 6}


def _skip(data, at: int, wire: int, end: int) -> int:
    if wire == pw.VARINT:
        return pw.varint(data, at)[1]
    if wire == pw.FIXED64:
        size = 8
    elif wire == pw.FIXED32:
        size = 4
    elif wire == pw.BYTES:
        size, at = pw.varint(data, at)
    else:
        raise pw.WireError(f"unsupported wire type {wire}")
    if at + size > end:
        raise pw.WireError("truncated field")
    return at + size


def _level(data, at: int, end: int) -> tuple[int | None, int | None]:
    price = qty = None
    read = pw.varint
    while at < end:
        tag = data[at]
        if tag < 0x80:
            at += 1
        else:
            tag, at = read(data, at)
        if tag & 7 != pw.VARINT:
            at = _skip(data, at, tag & 7, end)
            continue
        value = data[at]
        if value < 0x80:
            at += 1
        else:
            value, at = read(data, at)
        number = tag >> 3
        if number == 1:
            price = value - pw.WRAP if value >= pw.SIGN else value
        elif number == 2:
            qty = value - pw.WRAP if value >= pw.SIGN else value
    if at > end:
        raise pw.WireError("truncated level")
    return (price, qty) if price and price > 0 else (None, None)


def _book_row(data, at: int, end: int) -> list:
    row: list = [None, None, None, None, None, None, None]
    read = pw.varint
    while at < end:
        tag = data[at]
        if tag < 0x80:
            at += 1
        else:
            tag, at = read(data, at)
        wire = tag & 7
        if wire == pw.VARINT:
            value = data[at]
            if value < 0x80:
                at += 1
            else:
                value, at = read(data, at)
            slot = ROW_VARINTS.get(tag >> 3)
            if slot is not None:
                row[slot] = value - pw.WRAP if value >= pw.SIGN else value
        elif wire == pw.BYTES:
            size = data[at]
            if size < 0x80:
                at += 1
            else:
                size, at = read(data, at)
            stop = at + size
            if stop > end:
                raise pw.WireError("truncated length-delimited field")
            side = ROW_SIDES.get(tag >> 3)
            if side is not None and row[side] is None:
                row[side] = _level(data, at, stop)
            at = stop
        else:
            at = _skip(data, at, wire, end)
    if at > end:
        raise pw.WireError("truncated row")
    return row


def unwrap(message: bytes) -> tuple[str, memoryview | bytes | None]:
    for number, wire, value in pw.fields(message):
        if number != 2 or wire != pw.BYTES:
            continue
        kind, body = "", None
        for inner, inner_wire, inner_value in pw.fields(value):
            if inner == 1 and inner_wire == pw.BYTES:
                kind = bytes(inner_value).decode("utf-8", "replace").rsplit(".", 1)[-1]
            elif inner == 2 and inner_wire == pw.BYTES:
                body = inner_value
        return kind, body
    return "", None


def book_rows(body) -> list[list]:
    data = body if isinstance(body, bytes) else bytes(body)
    end = len(data)
    read = pw.varint
    out = []
    at = 0
    try:
        while at < end:
            tag = data[at]
            if tag < 0x80:
                at += 1
            else:
                tag, at = read(data, at)
            if tag != 0x12:
                at = _skip(data, at, tag & 7, end)
                continue
            size = data[at]
            if size < 0x80:
                at += 1
            else:
                size, at = read(data, at)
            stop = at + size
            if stop > end:
                raise pw.WireError("truncated length-delimited field")
            out.append(_book_row(data, at, stop))
            at = stop
    except IndexError:
        raise pw.WireError("truncated varint") from None
    return out


def index_rows(body) -> list[dict]:
    out = []
    for number, wire, row in pw.fields(body):
        if number not in (2, 3) or wire != pw.BYTES:
            continue
        item: dict = {}
        for n, w, value in pw.fields(row):
            if w == pw.BYTES and n in (1, 10):
                item["name" if n == 1 else "exchange"] = bytes(value).decode("utf-8", "replace")
            elif w == pw.VARINT and n in (2, 3, 11):
                item[{2: "ts", 3: "value", 11: "oi"}[n]] = pw.signed(value)
        out.append(item)
    return out


class NubraConnector(WebSocketConnector):
    broker = "nubra"
    per_connection = 2000
    quiet_ping = True

    def __init__(self, *args, transport: httpx.AsyncBaseTransport | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.transport = transport
        self.token = ""
        self.books: dict[int, Book] = {}
        self.names: dict[tuple[str, str], Named] = {}
        self.oi: dict[str, int] = {}
        self.last: dict[str, tuple[int, int | None]] = {}
        self.rejected = False

    def url(self, access: AccountAccess) -> str:
        return os.environ.get("NUBRA_WS_URL") or ""

    def headers(self, access: AccountAccess) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access.access_token}",
            "x-device-id": access.extra.get("device_id", ""),
        }

    async def on_connect(self, ws, access: AccountAccess) -> None:
        self.oi.clear()
        self.last.clear()
        await ws.send(f"batch_subscribe {self.token} orderbook_depth {DEPTH}")

    async def endpoint(self, access: AccountAccess) -> str:
        self.token = access.access_token
        if not access.extra.get("device_id"):
            raise FeedRejected("The Nubra session has no device id; log in to the account again.", auth=True)
        fixed = self.url(access)
        if fixed:
            return fixed
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15.0) as client:
                response = await client.get(
                    f"{os.environ.get('NUBRA_API_URL') or API}/userinfo",
                    headers={**self.headers(access), "Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise ConnectionError(f"Nubra's user info call failed ({type(exc).__name__})") from None
        if response.status_code in SESSION_STATUSES:
            raise FeedRejected("Nubra refused the session for the market feed; log in again.", auth=True)
        try:
            body = response.json()
        except ValueError:
            body = {}
        data = body.get("data", body) if isinstance(body, dict) else {}
        env = data.get("env_info") if isinstance(data, dict) else None
        found = env.get("market_ws_url") if isinstance(env, dict) else None
        if isinstance(found, str) and found.startswith("wss://"):
            return found
        log.info(
            "%s: Nubra gave no market socket address (HTTP %s); using %s",
            self.name,
            response.status_code,
            URL,
        )
        return URL

    def _plan(self, items: list[Subscription], keep: bool) -> tuple[list[int], dict[str, list[str]]]:
        books: list[int] = []
        named: dict[str, list[str]] = {}
        for item in items:
            segment = item.key.partition(":")[0]
            index = INDEX_CODES.get("nubra", {}).get(item.key)
            if segment in INDICES:
                if index is None:
                    log.warning("%s: no Nubra index name for %s", self.name, item.key)
                    continue
                self._name(index[0], str(index[2]), item.key, True, keep, named)
                continue
            exchange = (item.exchange or EXCHANGES.get(segment, "")).upper()
            try:
                ref = int(item.token)
            except ValueError:
                log.warning("%s: Nubra ref_id %r of %s isn't a number", self.name, item.token, item.key)
                continue
            if keep:
                lot = max(int(item.lot_size or 1), 1) if segment in QUANTITY_IN_UNITS else 1
                self.books[ref] = (item.key, lot, segment in DERIVATIVES)
            else:
                self.books.pop(ref, None)
                self.oi.pop(item.key, None)
                self.last.pop(item.key, None)
            books.append(ref)
            if segment in DERIVATIVES and (self.options.open_interest or not keep) and item.symbol:
                self._name(exchange, item.symbol, item.key, False, keep, named)
        return books, named

    def _name(self, exchange: str, name: str, key: str, index: bool, keep: bool, named: dict) -> None:
        if " " in name:
            log.warning("%s: Nubra name %r of %s has a space; not subscribed", self.name, name, key)
            return
        ident = (exchange.upper(), name.upper())
        if keep:
            self.names[ident] = (key, index)
        else:
            self.names.pop(ident, None)
        named.setdefault(exchange.upper(), []).append(name)

    def _messages(self, verb: str, books: list[int], named: dict[str, list[str]]) -> list[str]:
        out = []
        for n in range(0, len(books), CHUNK):
            payload = json.dumps({"instruments": books[n : n + CHUNK], "indexes": []}, separators=(",", ":"))
            out.append(f"{verb} {self.token} orderbook {payload}")
        for exchange, names in named.items():
            for n in range(0, len(names), CHUNK):
                payload = json.dumps(
                    {"instruments": [], "indexes": names[n : n + CHUNK]}, separators=(",", ":")
                )
                out.append(f"{verb} {self.token} index {payload} {exchange}")
        return out

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("batch_subscribe", *self._plan(items, True))

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        return self._messages("batch_unsubscribe", *self._plan(items, False))

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        kind, body = unwrap(message)
        if body is None:
            return []
        if kind == ORDERBOOK:
            return self._books(body, recv_ms)
        if kind == INDEX:
            return self._indices(body, recv_ms)
        return []

    def _books(self, body, recv_ms: int) -> list[Tick]:
        out = []
        books = self.books
        known = self.oi
        source = self.source
        for ts, ltp, ltq, volume, ref, bid, ask in book_rows(body):
            entry = books.get(ref)
            if entry is None or not ltp or ltp <= 0:
                continue
            key, lot, derivative = entry
            vol = _lots(0 if volume is None else volume, lot)
            if derivative:
                self.last[key] = (ltp, vol)
            bid_price = bid_qty = ask_price = ask_qty = None
            if bid is not None and bid[0] is not None:
                bid_price, bid_qty = bid[0], _lots(bid[1], lot)
            if ask is not None and ask[0] is not None:
                ask_price, ask_qty = ask[0], _lots(ask[1], lot)
            out.append(
                Tick(
                    key,
                    _ms(ts),
                    None,
                    recv_ms,
                    ltp,
                    _lots(ltq, lot),
                    vol,
                    None,
                    known.get(key) if derivative else None,
                    bid_price,
                    ask_price,
                    bid_qty,
                    ask_qty,
                    source,
                )
            )
        return out

    def _indices(self, body, recv_ms: int) -> list[Tick]:
        out = []
        for row in index_rows(body):
            name = str(row.get("name") or "").upper()
            exchange = str(row.get("exchange") or "").upper()
            entry = self.names.get((exchange, name))
            if entry is None:
                entry = next((e for (_, n), e in self.names.items() if n == name), None)
            if entry is None:
                continue
            key, index = entry
            if not index:
                oi = row.get("oi")
                if oi is not None and oi >= 0 and self.options.open_interest:
                    previous = self.oi.get(key)
                    self.oi[key] = oi
                    last = self.last.get(key)
                    if last is not None and oi != previous:
                        out.append(
                            Tick(
                                key,
                                _ms(row.get("ts")),
                                None,
                                recv_ms,
                                last[0],
                                volume=last[1],
                                oi=oi,
                                source=self.source,
                                oi_only=True,
                            )
                        )
                continue
            value = row.get("value")
            if value and value > 0:
                out.append(Tick(key, _ms(row.get("ts")), None, recv_ms, value, source=self.source))
        return out

    def on_text(self, message: str) -> None:
        text = message.strip()
        if text.lower().startswith("invalid token"):
            self.rejected = True
            self.error = "Nubra refused the session token on the market feed."
            log.warning("%s: %s", self.name, self.error)
            self.restart("invalid token")
            return
        if any(word in text for word in ("Error", "Exception", "Failed", "error", "failed")):
            self.error = f"Nubra: {text[:280]}"
            log.warning("%s: %s", self.name, self.error)
            return
        log.info("%s: Nubra: %s", self.name, text[:300])

    def is_auth_failure(self, exc: BaseException) -> bool:
        if self.rejected:
            self.rejected = False
            return True
        if isinstance(exc, FeedRejected):
            return exc.auth
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in SESSION_STATUSES

    def health(self) -> ConnectorHealth:
        health = super().health()
        health.extra.update(open_interest=len(self.oi))
        return health
