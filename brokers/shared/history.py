from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

import httpx

from ..network.http import http_client
from ..network.route import Route
from .base import IST, BrokerError, BrokerReply
from .capabilities import FO_SEGMENTS, MINUTE, SECOND, Window
from .quotes import Pacer

Row = tuple[int, int, int, int, int, int, int | None]

TIMEOUT = httpx.Timeout(60.0, connect=10.0)


@dataclass(frozen=True)
class HistoryItem:
    key: str
    segment: str
    token: str
    symbol: str
    exchange: str
    lot_size: int = 0


@dataclass(frozen=True)
class HistoryLimits:
    max_days: int
    oi: bool
    windows: tuple[Window, ...]
    depth_days: int | None = None
    verified: bool = True
    source: str = ""
    oi_request: bool = False
    daily_days: int | None = None


class NoHistoryAccess(BrokerError):
    kind = "permission"


class OutOfRange(BrokerError):
    kind = "out_of_range"

    def __init__(self, message: str, earliest: date | None = None, *, reply: BrokerReply | None = None):
        super().__init__(message, reply=reply)
        self.earliest = earliest


HISTORY: dict[str, HistoryLimits] = {
    "kite": HistoryLimits(
        60,
        True,
        (Window(2, SECOND),),
        source="https://kite.trade/docs/connect/v3/historical/",
        daily_days=2000,
    ),
    "fyers": HistoryLimits(
        97,
        True,
        (Window(4, SECOND), Window(150, MINUTE)),
        depth_days=364,
        source="https://myapi.fyers.in/docsv3",
        daily_days=366,
    ),
    "angelone": HistoryLimits(
        30,
        True,
        (Window(1, SECOND), Window(9, 15 * SECOND), Window(33, MINUTE)),
        source="https://smartapi.angelbroking.com/docs/RateLimit",
        oi_request=True,
        daily_days=2000,
    ),
    "fivepaisa": HistoryLimits(
        120,
        False,
        (Window(2, SECOND),),
        source="https://xstream.5paisa.com/dev-docs/market-data-system/historical-candles",
        daily_days=2000,
    ),
    "delta": HistoryLimits(
        7,
        True,
        (Window(10, SECOND), Window(1000, MINUTE)),
        source="https://docs.delta.exchange/#get-ohlc-candles",
    ),
    "arrow": HistoryLimits(
        60,
        True,
        (Window(5, SECOND),),
        source="https://docs.arrow.trade/rest-api/historical-candle-data/",
        daily_days=365,
    ),
    "upstox": HistoryLimits(
        30,
        True,
        (Window(10, SECOND), Window(250, MINUTE), Window(1000, 30 * MINUTE)),
        source="https://upstox.com/developer/api-documentation/v3/get-historical-candle-data",
        daily_days=3649,
    ),
    "nubra": HistoryLimits(
        30,
        True,
        (Window(1, SECOND), Window(50, MINUTE)),
        depth_days=90,
        source="https://nubra.io/products/api/docs/rest-api-v3/market-data/historical-market-data.html",
        daily_days=365,
    ),
    "pocketful": HistoryLimits(
        60,
        False,
        (Window(5, SECOND), Window(500, MINUTE), Window(2500, 60 * MINUTE)),
        source="https://api.pocketful.in/docs/curl/chart-data",
    ),
    "kotak": HistoryLimits(
        30,
        False,
        (Window(1, 1.5 * SECOND),),
        source="https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/historical-data.md",
    ),
}
PUBLIC_HISTORY = frozenset({"delta"})


def sustained_rate(broker: str) -> float:
    return min(window.limit / window.seconds for window in HISTORY[broker].windows)


def history_client(
    transport: httpx.AsyncBaseTransport | None, route: Route | None = None, **kwargs
) -> httpx.AsyncClient:
    return http_client(transport, route, timeout=TIMEOUT, **kwargs)


@asynccontextmanager
async def borrowed(
    http: httpx.AsyncClient | None, factory: Callable[[], httpx.AsyncClient]
) -> AsyncIterator[httpx.AsyncClient]:
    if http is not None:
        yield http
        return
    async with factory() as client:
        yield client


async def pace(pacer: Pacer | None) -> None:
    if pacer is not None:
        await pacer.acquire()


def spans(start: date, end: date, days: int) -> list[tuple[date, date]]:
    out = []
    step = timedelta(days=max(days, 1))
    while start <= end:
        last = min(end, start + step - timedelta(days=1))
        out.append((start, last))
        start = last + timedelta(days=1)
    return out


def chunk_days(broker: str, daily: bool = False) -> int:
    limits = HISTORY[broker]
    return (limits.daily_days or limits.max_days) if daily else limits.max_days


def wants_oi(item: HistoryItem, oi: bool) -> bool:
    return oi and item.segment in FO_SEGMENTS


def paise(value: object) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError("not a price")
    return int(Decimal(str(value)).scaleb(2).to_integral_value(ROUND_HALF_UP))


def whole(value: object) -> int:
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("not a number")
    return abs(int(Decimal(str(value)).to_integral_value(ROUND_HALF_UP)))


def minute_ms(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("not a time")
    if isinstance(value, (int, float)):
        return int(value) * 1000
    moment = datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST)
    return int(moment.timestamp()) * 1000


def candle(row: object, *, volume_factor: int = 1) -> Row | None:
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    try:
        return (
            minute_ms(row[0]),
            paise(row[1]),
            paise(row[2]),
            paise(row[3]),
            paise(row[4]),
            whole(row[5]) * volume_factor,
            None,
        )
    except (ValueError, TypeError, ArithmeticError):
        return None


def optional(value: object) -> int | None:
    try:
        return whole(value)
    except (ValueError, TypeError, ArithmeticError):
        return None


def day_ms(day: date) -> int:
    return int(datetime.combine(day, time(), IST).timestamp()) * 1000


def moment_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def last_moment(end: date, until: datetime | None) -> datetime:
    close = datetime.combine(end, time(23, 59, 59), IST)
    if until is None:
        return close
    return min(close, until.astimezone(IST) - timedelta(seconds=1))


def ordered(rows: Iterable[Row], start: date, end: date, until: datetime | None = None) -> list[Row]:
    first, stop = day_ms(start), day_ms(end + timedelta(days=1))
    if until is not None:
        stop = min(stop, moment_ms(until))
    kept = {row[0]: row for row in rows if first <= row[0] < stop}
    return sorted(kept.values(), key=lambda row: row[0])
