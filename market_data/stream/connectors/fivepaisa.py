from __future__ import annotations

import base64
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from brokers.shared.capabilities import INDEX_CODES
from core.marketdata.ticks import Tick, paise

from .base import AccountAccess, ConnectorHealth, Subscription, WebSocketConnector

log = logging.getLogger("volrix.stream.fivepaisa")

HOSTS = {"A": "aopenfeed.5paisa.com", "B": "bopenfeed.5paisa.com"}
DEFAULT_HOST = "openfeed.5paisa.com"
PATH = "/feeds/api/chat"
CHUNK = 100

FEED = "MarketFeedV3"
OPEN_INTEREST = "GetScripInfoForFuture"
SUBSCRIBE = "Subscribe"
UNSUBSCRIBE = "Unsubscribe"

SEGMENTS = {
    "NSE_EQ": ("N", "C"),
    "NSE_FO": ("N", "D"),
    "BSE_EQ": ("B", "C"),
    "BSE_FO": ("B", "D"),
    "MCX_FO": ("M", "D"),
    "NSE_INDEX": ("N", "C"),
    "BSE_INDEX": ("B", "C"),
}
DERIVATIVES = frozenset({"NSE_FO", "BSE_FO", "MCX_FO"})
INDICES = frozenset({"NSE_INDEX", "BSE_INDEX"})

IST = timezone(timedelta(hours=5, minutes=30))
NET_DATE = re.compile(r"^/Date\((-?\d+)(?:[+-]\d{4})?\)/$")
DATE_FORMATS = ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y/%m/%d %H:%M:%S")
FIRST_MS = 946684800000

Scrip = tuple[str, str, int]


def epoch_ms(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return _number_ms(value)
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\\/", "/")
    if not text:
        return None
    match = NET_DATE.match(text)
    if match:
        ms = int(match.group(1))
        return ms if ms >= FIRST_MS else None
    if text.lstrip("-").isdigit():
        return _number_ms(int(text))
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        stamp = None
        for form in DATE_FORMATS:
            try:
                stamp = datetime.strptime(text, form)
                break
            except ValueError:
                continue
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=IST)
    ms = int(stamp.timestamp() * 1000)
    return ms if ms >= FIRST_MS else None


def _number_ms(value: float) -> int | None:
    if value >= FIRST_MS:
        return int(value)
    if value >= FIRST_MS // 1000:
        return int(value * 1000)
    return None


def _int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _price(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return paise(number) if number > 0 else None


def _side(rate, qty) -> tuple[int | None, int | None]:
    price = _price(rate)
    if price is None:
        return None, None
    amount = _int(qty)
    return price, amount if amount is not None and amount >= 0 else None


def _scrip_of(row: dict) -> Scrip | None:
    token = _int(row.get("Token", row.get("ScripCode")))
    if token is None:
        return None
    return str(row.get("Exch") or ""), str(row.get("ExchType") or ""), token


def redirect_host(access_token: str) -> str:
    try:
        part = access_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return DEFAULT_HOST
    server = claims.get("RedirectServer") if isinstance(claims, dict) else None
    return HOSTS.get(str(server or "").upper(), DEFAULT_HOST)


def scrip(item: Subscription) -> Scrip:
    segment = item.key.partition(":")[0]
    index = INDEX_CODES["fivepaisa"].get(item.key)
    if index is not None:
        return index[0], index[1], index[2]
    exch, kind = SEGMENTS[segment]
    return (item.exchange or exch).upper()[:1], kind, int(item.token)


def is_derivative(item: Subscription) -> bool:
    return item.key.partition(":")[0] in DERIVATIVES


def parse_rows(
    rows: list, keys: dict[Scrip, str], oi: dict[str, int], source: str, recv_ms: int
) -> list[Tick]:
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        found = _scrip_of(row)
        key = keys.get(found) if found else None
        if key is None:
            continue
        if "OpenInterest" in row and "LastRate" not in row:
            value = _int(row.get("OpenInterest"))
            if value is not None and value >= 0:
                oi[key] = value
            continue
        ltp = _price(row.get("LastRate"))
        if ltp is None:
            continue
        stamp = epoch_ms(row.get("TickDt"))
        if stamp is None:
            stamp = epoch_ms(row.get("TimeStamp"))
        tick = Tick(key, stamp, None, recv_ms, ltp, source=source)
        if key.partition(":")[0] not in INDICES:
            tick.ltt = stamp
            tick.ltq = _int(row.get("LastQty"))
            tick.volume = _int(row.get("TotalQty"))
            tick.atp = _price(row.get("AvgRate"))
            tick.oi = oi.get(key)
            tick.bid, tick.bid_qty = _side(row.get("BidRate"), row.get("BidQty"))
            tick.ask, tick.ask_qty = _side(row.get("OffRate"), row.get("OffQty"))
        out.append(tick)
    return out


class FivePaisaConnector(WebSocketConnector):
    broker = "fivepaisa"
    per_connection = 1000
    exclusive_socket = True
    text_frames = True
    quiet_ping = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.client_code = ""
        self.keys: dict[Scrip, str] = {}
        self.oi_keys: set[str] = set()
        self.oi: dict[str, int] = {}
        self.empty: set[str] = set()

    @property
    def slots(self) -> int:
        return len(self.subscriptions) + len(self.oi_keys)

    @property
    def room(self) -> int:
        free = max(self.capacity - self.slots, 0)
        return max(1, free // 2) if free and self.options.open_interest else free

    def cost(self, item: Subscription) -> int:
        return 2 if self.options.open_interest and is_derivative(item) else 1

    def url(self, access: AccountAccess) -> str:
        base = os.environ.get("FIVEPAISA_WS_URL") or f"wss://{redirect_host(access.access_token)}{PATH}"
        return f"{base}?Value1={access.access_token}|{self.code_of(access)}"

    @staticmethod
    def code_of(access: AccountAccess) -> str:
        return access.client_id or access.credentials.get("client_code", "")

    async def on_connect(self, ws, access: AccountAccess) -> None:
        self.client_code = self.code_of(access)
        self.oi_keys.clear()
        self.oi.clear()

    def fresh(self, items: list[Subscription]) -> list[Subscription]:
        free = self.capacity - self.slots
        fresh: dict[str, Subscription] = {}
        for item in items:
            if item.key in self.subscriptions or item.key in fresh:
                continue
            need = self.cost(item)
            if need > free:
                if free <= 0:
                    break
                continue
            free -= need
            fresh[item.key] = item
        return list(fresh.values())

    def message(self, method: str, operation: str, scrips: list[Scrip]) -> list[str]:
        return [
            json.dumps(
                {
                    "Method": method,
                    "Operation": operation,
                    "ClientCode": self.client_code,
                    "MarketFeedData": [
                        {"Exch": e, "ExchType": t, "ScripCode": c} for e, t, c in scrips[n : n + CHUNK]
                    ],
                },
                separators=(",", ":"),
            )
            for n in range(0, len(scrips), CHUNK)
        ]

    def subscribe_messages(self, items: list[Subscription]) -> list[str]:
        feed, interest = [], []
        for item in items:
            code = scrip(item)
            self.keys[code] = item.key
            feed.append(code)
            if (
                self.options.open_interest
                and is_derivative(item)
                and item.key not in self.oi_keys
                and self.slots < self.capacity
            ):
                self.oi_keys.add(item.key)
                interest.append(code)
        return self.message(FEED, SUBSCRIBE, feed) + self.message(OPEN_INTEREST, SUBSCRIBE, interest)

    def unsubscribe_messages(self, items: list[Subscription]) -> list[str]:
        feed, interest = [], []
        for item in items:
            code = scrip(item)
            self.keys.pop(code, None)
            self.oi.pop(item.key, None)
            self.empty.discard(item.key)
            feed.append(code)
            if item.key in self.oi_keys:
                self.oi_keys.discard(item.key)
                interest.append(code)
        return self.message(FEED, UNSUBSCRIBE, feed) + self.message(OPEN_INTEREST, UNSUBSCRIBE, interest)

    def parse(self, message: bytes, recv_ms: int) -> list[Tick]:
        text = message.decode("utf-8", errors="replace").strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except ValueError:
            self.on_text(text)
            return []
        rows = data if isinstance(data, list) else [data]
        if not self.options.open_interest and self.oi:
            self.oi.clear()
        for row in rows:
            if not isinstance(row, dict):
                continue
            if "LastRate" in row:
                if not _price(row.get("LastRate")) and not _price(row.get("PClose")):
                    self.no_data(row)
            elif "OpenInterest" not in row:
                self.on_text(json.dumps(row))
        return parse_rows(rows, self.keys, self.oi, self.source, recv_ms)

    def no_data(self, row: dict) -> None:
        found = _scrip_of(row)
        key = self.keys.get(found) if found else None
        if key is None or key in self.empty:
            return
        self.empty.add(key)
        log.info("%s: 5paisa has no data yet for %s (scrip code %s)", self.name, key, found[2])

    def on_text(self, message: str) -> None:
        try:
            data = json.loads(message)
        except ValueError:
            data = None
        if isinstance(data, dict):
            text = data.get("Message") or data.get("message") or data.get("error") or data.get("Error")
            if text:
                self.error = str(text)[:300]
                log.warning("%s: 5paisa error: %s", self.name, self.error)
                return
            log.info("%s: 5paisa message: %s", self.name, message[:300])
            return
        self.error = message[:300]
        log.warning("%s: 5paisa: %s", self.name, self.error)

    def is_auth_failure(self, exc: BaseException) -> bool:
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", None) in (401, 403)

    def health(self) -> ConnectorHealth:
        health = super().health()
        health.extra.update(slots=self.slots, open_interest_subscriptions=len(self.oi_keys))
        return health
