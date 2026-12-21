from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from ..network.route import Route
from ..shared.base import IST, Answer, BrokerError, BrokerUnreachable, RateLimited, Session, json_or_none
from ..shared.history import HistoryItem, Row, borrowed, history_client, ordered, pace, paise
from ..shared.quotes import Pacer
from .api import BROKER, read

BASE_URL = "https://api.india.delta.exchange"
CANDLES = "/v2/history/candles"
RESOLUTION = "1m"
DAY_SECONDS = 86_400


def day_bounds(day: date) -> tuple[int, int]:
    start = int(datetime.combine(day, time(), IST).timestamp())
    return start, start + DAY_SECONDS - 60


def _number(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def contracts(coins: Any, per_coin: int) -> int | None:
    number = _number(coins)
    if number is None or number < 0:
        return None
    scaled = number * per_coin if per_coin > 1 else number
    return int(scaled.to_integral_value(ROUND_HALF_UP))


def parse(data: Any, answer: Answer | None = None) -> dict[int, dict[str, Any]]:
    if not isinstance(data, dict) or data.get("success") is False:
        error = data.get("error") if isinstance(data, dict) else None
        raise BrokerError(
            f"Delta Exchange refused the candles request ({error or 'no detail'}).",
            reply=answer.reply if answer else None,
        )
    rows = data.get("result")
    if not isinstance(rows, list):
        raise BrokerError(
            "Delta Exchange sent candles without a result list.", reply=answer.reply if answer else None
        )
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        stamp = row.get("time")
        if isinstance(stamp, bool) or not isinstance(stamp, int | float) or int(stamp) % 60:
            continue
        out[int(stamp)] = row
    return out


def rows_of(price: dict[int, dict[str, Any]], oi: dict[int, dict[str, Any]], per_coin: int) -> list[Row]:
    out: list[Row] = []
    for stamp in sorted(price):
        row = price[stamp]
        try:
            candle = (
                stamp * 1000,
                paise(row["open"]),
                paise(row["high"]),
                paise(row["low"]),
                paise(row["close"]),
            )
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
        volume = _number(row.get("volume"))
        size = int(volume.to_integral_value(ROUND_HALF_UP)) if volume is not None and volume > 0 else 0
        interest = oi.get(stamp)
        out.append((*candle, size, contracts(interest.get("close"), per_coin) if interest else None))
    return out


class DeltaHistory:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, route: Route | None = None):
        self._transport = transport
        self.route = route

    def history_http(self) -> httpx.AsyncClient:
        return history_client(self._transport, self.route, base_url=BASE_URL)

    async def _series(
        self,
        client: httpx.AsyncClient,
        symbol: str,
        day: date,
        pacer: Pacer | None,
        until: datetime | None = None,
    ):
        first, last = day_bounds(day)
        if until is not None:
            last = min(last, int(until.timestamp()) // 60 * 60 - 60)
        await pace(pacer)
        try:
            response = await client.get(
                CANDLES, params={"symbol": symbol, "resolution": RESOLUTION, "start": first, "end": last}
            )
        except httpx.HTTPError as exc:
            raise BrokerUnreachable(f"Couldn't reach Delta Exchange ({type(exc).__name__}).") from None
        data = json_or_none(response)
        answer = Answer(BROKER, response, data, read)
        if response.status_code == 429:
            raise RateLimited("Delta Exchange is rate limiting (429).", reply=answer.reply)
        if response.status_code >= 500:
            raise BrokerError(
                f"Delta Exchange answered {response.status_code}.", status=503, reply=answer.reply
            )
        if data is None:
            raise BrokerError(f"Delta Exchange sent no JSON ({response.status_code}).", reply=answer.reply)
        if response.status_code >= 400:
            error = data.get("error") if isinstance(data, dict) else None
            raise BrokerError(
                f"Delta Exchange refused {symbol} ({error or response.status_code}).", reply=answer.reply
            )
        return parse(data, answer)

    async def candles(
        self,
        credentials: dict[str, str],
        session: Session,
        item: HistoryItem,
        start: date,
        end: date,
        *,
        oi: bool = True,
        pacer: Pacer | None = None,
        http: httpx.AsyncClient | None = None,
        until: datetime | None = None,
    ) -> list[Row]:
        rows: list[Row] = []
        async with borrowed(http, self.history_http) as client:
            day = end
            while day >= start:
                price = await self._series(client, item.symbol, day, pacer, until)
                interest = (
                    await self._series(client, f"OI:{item.symbol}", day, pacer, until) if oi and price else {}
                )
                rows.extend(rows_of(price, interest, item.lot_size))
                day -= timedelta(days=1)
        return ordered(rows, start, end, until)
