from __future__ import annotations

import datetime as dt
import logging
import math
import re
import sys
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

import numpy as np

from core.marketdata.codec import decode_candles, decode_greeks
from core.marketdata.daily import INDICES
from core.marketdata.store import bar_key, candle_day, greeks_key
from strategy.sdk.base.support import stamps_through
from strategy.sdk.market import candles as grid
from strategy.sdk.market import earlier_days
from strategy.sdk.market import expiries as listed_expiries
from strategy.sdk.market.expiries import last_per_month
from strategy.sdk.market.instruments import CONTINUOUS_SUFFIXES, INDEX_SNAPSHOT_SPOTS, STOCK_SNAPSHOT_SPOTS
from strategy.sdk.market.npdata import NPYData, later_than
from strategy.sdk.market.series import _CandleSeries, _Series

if TYPE_CHECKING:
    import polars as pl

IST_OFFSET_MS = 19_800_000
EPOCH = dt.datetime(1970, 1, 1)
MINUTE = dt.timedelta(minutes=1)
FO_SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO")
CASH_SEGMENTS = ("NSE_EQ", "BSE_EQ")
SPOT_SEGMENTS = ("NSE_INDEX", "BSE_INDEX", "NSE_EQ", "BSE_EQ", "MCX_INDEX")
STRIKE_DIFF = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
    "SENSEX": 100,
    "FINNIFTY": 50,
    "MIDCPNIFTY": 25,
    "NIFTYNXT50": 100,
    "BANKEX": 100,
}
REGULAR_SESSIONS = {
    "NSE_FO": ((dt.time(9, 15), dt.time(15, 45)),),
    "BSE_FO": ((dt.time(9, 15), dt.time(15, 45)),),
    "NSE_EQ": ((dt.time(9, 15), dt.time(15, 30)),),
    "BSE_EQ": ((dt.time(9, 15), dt.time(15, 30)),),
    "MCX_FO": ((dt.time(9, 0), dt.time(23, 30)),),
}
CONTINUOUS = re.compile(r"^(?P<root>.+)-(?P<rank>I{1,3})$")
OPTION = re.compile(r"^(?P<root>.+?)(?P<expiry>\d{2}[A-Z]{3}\d{2})(?P<strike>\d+(?:\.\d+)?)(?P<side>CE|PE)$")
FUTURE = re.compile(r"^(?P<root>.+?)(?P<expiry>\d{2}[A-Z]{3}\d{2})FUT$")
DERIVED_NAME = re.compile(r"^(?:.+_ATM_\d{8}|\d{8}_FUT)$")
UINT64_LIMIT = float(2**64)
CANDLE_COLUMNS = ("open", "high", "low", "close", "volume", "oi")
GREEK_COLUMNS = ("iv", "delta", "gamma", "theta", "vega")
HISTORY_DAYS = 30
SPOT_HISTORY_DAYS = 500
PREFETCH_SERIES = 256
KEPT_FRAMES = 256
GAP_SPANS = 8
INDEX_EXPIRY_STOP_FROM = dt.date(2026, 12, 7)
INDEX_EXPIRY_STOP = dt.time(15, 30)
CASH_SESSION_SEGMENTS = ("NSE_INDEX", "BSE_INDEX", "NSE_EQ", "BSE_EQ")
REFERENCE_NAMES = {"INDIAVIX": "INDIA VIX"}
REFERENCE_SYMBOLS = {name: symbol for symbol, name in REFERENCE_NAMES.items()}
MCX_CONTINUOUS = ("GOLD", "GOLDM", "SILVER", "SILVERM", "NATURALGAS", "NATGASMINI", "CRUDEOIL", "CRUDEOILM")
TRADING_DAYS_BACK = 400
TRADING_DAYS_AHEAD = 120
DAILY_RETRY = 60.0
UNFED_AFTER = dt.timedelta(minutes=5)

log = logging.getLogger("volrix.strategy.data")

def read_failures() -> tuple[type[BaseException], ...]:
    found = sys.modules.get("redis.exceptions")
    return (OSError,) if found is None else (OSError, found.RedisError)


def naive_ist(ms: int) -> dt.datetime:
    return EPOCH + dt.timedelta(milliseconds=ms + IST_OFFSET_MS)


def ist_ms(moment: dt.datetime) -> int:
    if moment.tzinfo is not None:
        return int(moment.timestamp() * 1000)
    return (moment - EPOCH) // dt.timedelta(milliseconds=1) - IST_OFFSET_MS


def as_day(value) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        return dt.date.fromisoformat(value[:10])
    if isinstance(value, np.datetime64):
        return value.astype("datetime64[D]").item()
    raise TypeError("date must be a date, datetime, or ISO date string")


def as_moment(value) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, np.datetime64):
        value = value.astype("datetime64[us]").item()
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value)
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else value
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time())
    return None


def strike_text(strike) -> str:
    value = float(strike)
    if value.is_integer():
        return str(int(value))
    return format(value, "f").rstrip("0").rstrip(".")


def parse_expiry(text: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(text, "%d%b%y").date()
    except ValueError:
        return None


def _f32(value) -> float:
    return float(np.float32(value))


def _number(value) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class DataFetch:
    def __init__(self, data: LiveData):
        self._data = data

    def _format_strike_component(self, strike):
        return strike_text(strike)

    def _expiry_prefix(self, expiry):
        return as_day(expiry).strftime("%Y%m%d")

    def strikewithmoneyness(self, ltp, side, exp, moneyness="atm", timestamp=None):
        data = self._data
        if data.kind == "mcx":
            return self.synthetic_strikewithmoneyness(
                exp=exp, side=side, moneyness=moneyness, timestamp=timestamp
            )
        if isinstance(exp, dt.datetime):
            exp = exp.date()
        strikes = data.traded_strikes(exp, timestamp)
        if not strikes:
            return False
        ltp = float(ltp)
        if not np.isfinite(ltp):
            nearest = 0
        else:
            index = int(np.searchsorted(strikes, ltp, side="left"))
            if index == 0:
                nearest = 0
            elif index == len(strikes):
                nearest = len(strikes) - 1
            else:
                lower = index - 1
                nearest = lower if abs(ltp - strikes[lower]) <= abs(strikes[index] - ltp) else index
        return float(strikes[_shift(nearest, len(strikes), side, moneyness)])

    def synthetic_strikewithmoneyness(self, exp, side, moneyness="atm", timestamp=None):
        data = self._data
        if isinstance(exp, dt.datetime):
            exp = exp.date()
        moment = data.clamp_to_now(as_moment(timestamp))
        pairs = data.chain_closes(exp, moment, exact=False)
        candidates = [
            (strike, strike + values["CE"] - values["PE"])
            for strike, values in pairs.items()
            if "CE" in values and "PE" in values
        ]
        if not candidates:
            return False
        atm, _ = min(candidates, key=lambda item: abs(item[0] - item[1]))
        strikes = sorted({strike for strike, _ in candidates})
        nearest = min(range(len(strikes)), key=lambda index: abs(strikes[index] - atm))
        return float(strikes[_shift(nearest, len(strikes), side, moneyness)])

    def synthetic_futures_price(self, exp, timestamp, field="close"):
        if timestamp is None or field not in {"open", "close"}:
            return None
        data = self._data
        moment = as_moment(timestamp)
        pairs = data.chain_closes(as_day(exp), moment, exact=True, field=field)
        candidates = []
        for strike, values in pairs.items():
            if "CE" in values and "PE" in values:
                synthetic = strike + values["CE"] - values["PE"]
                candidates.append((abs(strike - synthetic), synthetic))
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[0])[1]


def _shift(nearest: int, size: int, side: str, moneyness) -> int:
    if isinstance(moneyness, bool) or not isinstance(moneyness, (int, str)):
        raise ValueError("moneyness must be str or int")
    if isinstance(moneyness, int):
        moneyness = (
            "atm" if moneyness == 0 else f"otm{abs(moneyness)}" if moneyness < 0 else f"itm{abs(moneyness)}"
        )
    if moneyness == "atm":
        return nearest
    steps = int(moneyness[3:])
    up = (moneyness[:3] == "itm" and side == "PE") or (moneyness[:3] == "otm" and side == "CE")
    target = nearest + steps if up else nearest - steps
    return max(0, min(target, size - 1))


class LiveData:
    fetch_class = DataFetch

    def __new__(cls, symbol=None, segment=None, *args, **kwargs):
        if cls is LiveData:
            from strategy.sdk.delta.delta_contracts import is_delta_underlying

            if is_delta_underlying(symbol, segment):
                from strategy.sdk.delta.delta_data import DeltaData

                cls = DeltaData
        return super().__new__(cls)

    def __init__(
        self,
        symbol: str,
        segment: str | None,
        timeframe,
        *,
        catalog,
        calendar,
        redis,
        data_dir,
        now: dt.datetime | None = None,
        history=None,
        expiries=None,
    ):
        name = (symbol or "").strip().upper()
        if not name:
            raise ValueError("Give the symbol (the underlying) this strategy trades.")
        self._catalog_source = catalog
        self.calendar = calendar
        self._redis = redis
        self.data_dir = Path(data_dir)
        self._history = history
        self._option_history = None
        self._daily: dict[str, tuple[dt.date, pl.DataFrame | None, float]] = {}
        self._daily_failing = False
        self._daily_views = {}
        self._mcx_daily: tuple[dt.date, pl.DataFrame | None] | None = None
        self._expiry_source = expiries
        self._expiry_warned: dt.date | None = None
        self.timeframe = max(1, int(timeframe or 1))
        self.dataFetch = self.fetch_class(self)
        self._resolved: dict[str, Any] = {}
        self._keys: dict[str, str] = {}
        self._bars: dict[tuple[str, dt.date], _CandleSeries] = {}
        self._greeks: dict[tuple[str, dt.date], _Series] = {}
        self._bars_read: dict[tuple[str, dt.date], int] = {}
        self._minute_ready: tuple[int, bool] | None = None
        self._read_errors = 0
        self._frames: OrderedDict[tuple, tuple] = OrderedDict()
        self.continuous_failed: set[str] = set()
        self._chains: dict[dt.date, Any] = {}
        self._strikes: dict[dt.date, list[float]] = {}
        self._traded: dict[dt.date, set[float]] = {}
        self._stamp_set: tuple[list, frozenset] | None = None
        self._quote_cache: dict[tuple, Any] = {}
        self._point_cache: dict[tuple, Any] = {}
        self._trading_days_for: dt.date | None = None
        self._prev_expiry_cache: dict[dt.date, tuple] = {}
        self._kept_previous: dict[dt.date, tuple] = {}
        self._sortedExp = None
        self._expiries = None
        self._prev_expiries = None
        self._previous_for = None
        self.strikeDiff = None
        self._currentTimeStamps = []
        self._currentminTimestamps = []
        self._allTimeStamps = []
        self.allTradingDays: list[dt.date] = []
        self.tradingDays: list[dt.date] = []
        self._currentTradingDays: list[dt.date] = []
        self._setup(name, segment)
        moment = as_moment(now) or dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(
            milliseconds=IST_OFFSET_MS
        )
        self._currentDay = None
        self._currentCandle = None
        self._dayPending = False
        self._history_floor: dict[str, dt.date] = {}
        self._earlier_used: dict[Any, tuple[bool, int]] = {}
        self._earlier_before: dict[Any, tuple[bool, int]] = {}
        self._exhausted: dict[tuple, dt.date] = {}
        self._unfed: list[tuple] = []
        self._unfed_seen: set[str] = set()
        self._open_days: dict[tuple[str, dt.date], bool] = {}
        self._daily_cache: dict[tuple, Any] = {}
        self.set_day(moment.date())
        self._dayPending = False

    def _catalog(self):
        source = self._catalog_source
        if hasattr(source, "folder") and hasattr(source, "cached_days"):
            return source.get()
        return source

    def _setup(self, name: str, segment: str | None) -> None:
        self._setup_underlying(self._catalog(), name, segment)

    def _setup_underlying(self, catalog, name: str, segment: str | None) -> None:
        wanted = (segment or "").strip().upper() or None
        if wanted in ("NSE_INDEX", "NSE"):
            wanted = "NSE_FO"
        elif wanted in ("BSE_INDEX", "BSE"):
            wanted = "BSE_FO"
        elif wanted in ("MCX_INDEX", "MCX"):
            wanted = "MCX_FO"
        item = None
        try:
            if wanted in CASH_SEGMENTS:
                item = catalog.underlying(name, wanted, cash=True)
            else:
                item = catalog.underlying(name, wanted)
        except LookupError:
            if wanted is None or wanted in CASH_SEGMENTS:
                item = catalog.underlying(name, None, cash=True)
            else:
                raise
        self.symbolName = name
        self.underlyingName = name
        self._root = item.name
        self.segment = item.segment
        if item.segment == "MCX_FO":
            self.kind = "mcx"
        elif item.segment in CASH_SEGMENTS or str(item.underlying_key or "").split(":")[0] in CASH_SEGMENTS:
            self.kind = "stock"
        else:
            self.kind = "index"
        self.calendar_segment = item.segment
        self._spot_key = item.underlying_key if self.kind != "mcx" else None
        self._lot_size = item.lot_size

    @property
    def underlying_key(self) -> str | None:
        if self.kind == "mcx":
            future = self._ranked_future(self._root, 0)
            return future.key if future is not None else None
        return self._spot_key

    def set_calendar(self, calendar) -> None:
        self.calendar = calendar
        self._trading_days_for = None
        if self._currentDay is not None:
            self._build_trading_days(self._currentDay)
            self.set_currentTimestamps(self._currentDay)

    def set_day(self, day) -> None:
        day = as_day(day)
        self._dayPending = self.kind != "delta"
        if day == self._currentDay:
            return
        self._currentDay = day
        if self._earlier_used:
            self._earlier_before, self._earlier_used = self._earlier_used, {}
        self._sortedExp = None
        self._expiries = None
        self._prev_expiries = None
        self._previous_for = None
        self._resolved = {}
        self._keys = {}
        self._chains = {}
        self._strikes = {}
        self._traded = {}
        self._frames = OrderedDict()
        self.continuous_failed = set()
        self._quote_cache = {}
        self._point_cache = {}
        self._exhausted = {}
        self._unfed = []
        self._unfed_seen = set()
        horizon = day - dt.timedelta(days=60)
        floors = self._history_floor
        for store in (self._bars, self._greeks):
            for entry in [
                entry
                for entry in store
                if entry[1] > day or (entry[1] < horizon and entry[1] < floors.get(entry[0], horizon))
            ]:
                del store[entry]
                self._bars_read.pop(entry, None)
        if floors:
            held = {entry[0] for store in (self._bars, self._greeks) for entry in store}
            self._history_floor = {name: floor for name, floor in floors.items() if name in held}
        self._build_trading_days(day)
        self._currentTradingDays = [d for d in self.allTradingDays if d < day]
        self.set_currentTimestamps(day)
        start = self.getDayStartTime()
        self._currentCandle = start

    def day_ready(self, day) -> bool:
        if self.kind == "delta":
            return True
        folder = getattr(self._catalog_source, "folder", None)
        if not callable(folder):
            return True
        try:
            current = folder()
        except LookupError:
            return False
        return current.name >= as_day(day).isoformat()

    def prefetch_earlier(self) -> int:
        wanted, self._earlier_before = self._earlier_before, {}
        if self._history is None or not wanted:
            return 0
        keys: set[str] = set()
        days: set[dt.date] = set()
        for item, (option, count) in list(wanted.items())[-PREFETCH_SERIES:]:
            earlier = self._currentTradingDays[-count:] if count > 0 else []
            if isinstance(item, tuple):
                self._continuous_days(item, earlier)
                continue
            missing = [d for d in earlier if not self._cached(item, d, option)]
            if missing:
                keys.add(item)
                days.update(missing)
        if keys:
            self._earlier(sorted(keys), sorted(days))
        return len(keys)

    def forget_today(self) -> None:
        day = self._currentDay
        for store in (self._bars, self._greeks):
            for entry in [entry for entry in store if entry[1] == day]:
                del store[entry]
                self._bars_read.pop(entry, None)
        self._traded = {}
        self._frames = OrderedDict()
        self._quote_cache = {}
        self._point_cache = {}
        if self._option_history is not None:
            self._option_history.forget_today()

    def set_clock(self, candle) -> None:
        moment = as_moment(candle)
        if moment.date() != self._currentDay:
            self.set_day(moment.date())
        elif self._currentCandle is not None and moment < self._currentCandle:
            self._traded = {}
        self._currentCandle = moment
        self.continuous_failed = set()
        self._dayPending = False
        self._quote_cache = {}
        self._point_cache = {}

    def set_minute_ready(self, minute: int, greeks_included: bool) -> None:
        self._minute_ready = minute, greeks_included
        self._quote_cache = {}
        self._point_cache = {}
        if self._currentCandle is not None and ist_ms(self._currentCandle) == minute:
            self._frames = OrderedDict()

    def _greeks_pending(self, minute: int) -> bool:
        return self._minute_ready == (minute, False)

    def pending_minute(self) -> int | None:
        ready = self._minute_ready
        return ready[0] if ready is not None and not ready[1] else None

    def _day(self, segment: str, day: dt.date):
        try:
            return self.calendar.day(segment, day)
        except (KeyError, AttributeError, TypeError, ValueError):
            return None

    def _sessions(self, day: dt.date) -> list[tuple[dt.time, dt.time]]:
        found = self._day(self.calendar_segment, day)
        if found is not None:
            return [(s.start, s.end) for s in found.sessions] if found.open else []
        if day.weekday() >= 5:
            return []
        return list(REGULAR_SESSIONS.get(self.calendar_segment, REGULAR_SESSIONS["NSE_FO"]))

    def _regular_sessions(self, day: dt.date) -> list[tuple[dt.time, dt.time]]:
        sessions = self._sessions(day)
        return sessions or list(REGULAR_SESSIONS.get(self.calendar_segment, REGULAR_SESSIONS["NSE_FO"]))

    def _is_open(self, day: dt.date) -> bool:
        entry = (self.calendar_segment, day)
        known = self._open_days.get(entry)
        if known is not None:
            return known
        found = self._day(self.calendar_segment, day)
        known = bool(found.open) if found is not None else day.weekday() < 5
        if len(self._open_days) > 20_000:
            self._open_days = {}
        self._open_days[entry] = known
        return known

    def _history_limit(self, instrument, continuous=None) -> int:
        if continuous:
            return SPOT_HISTORY_DAYS
        kind = getattr(instrument, "instrument_type", None)
        if kind in ("CE", "PE", "FUT") and getattr(instrument, "expiry", None) is not None:
            return HISTORY_DAYS
        return SPOT_HISTORY_DAYS

    def _earliest_day(self, limit: int = HISTORY_DAYS) -> dt.date:
        cache = self.__dict__.setdefault("_earliest_cache", {})
        entry = (self._currentDay, limit)
        if entry not in cache:
            if len(cache) > 8:
                cache.clear()
            days = self._last_trading_days(limit, limit)
            cache[entry] = days[0] if days else self._currentDay
        return cache[entry]

    def _trading_days_since(self, first: dt.date, limit: int = HISTORY_DAYS) -> list[dt.date]:
        first = max(first, self._earliest_day(limit))
        earlier = list(self._currentTradingDays or [])
        if earlier and first >= earlier[0]:
            return [d for d in earlier if d >= first]
        stop = earlier[0] if earlier else self._currentDay
        extra = []
        moment = first
        while moment < stop:
            if self._is_open(moment):
                extra.append(moment)
            moment += dt.timedelta(days=1)
        return extra + earlier

    def _last_trading_days(self, count: int, limit: int = HISTORY_DAYS) -> list[dt.date]:
        earlier = list(self._currentTradingDays or [])
        count = min(count, limit)
        if count <= 0:
            return []
        if len(earlier) >= count:
            return earlier[-count:]
        moment = (earlier[0] if earlier else self._currentDay) - dt.timedelta(days=1)
        extra = []
        floor = self._currentDay - dt.timedelta(days=2 * limit + 30)
        while len(earlier) + len(extra) < count and moment >= floor:
            if self._is_open(moment):
                extra.append(moment)
            moment -= dt.timedelta(days=1)
        return extra[::-1] + earlier

    def _build_trading_days(self, day: dt.date) -> None:
        if self._trading_days_for == day:
            return
        first = day - dt.timedelta(days=TRADING_DAYS_BACK)
        days = [first + dt.timedelta(days=n) for n in range(TRADING_DAYS_BACK + TRADING_DAYS_AHEAD)]
        self.allTradingDays = [d for d in days if self._is_open(d)]
        self.tradingDays = list(self.allTradingDays)
        self._trading_days_for = day

    def _origin(self, day: dt.date) -> dt.time:
        if self.kind == "mcx":
            return self._mcx_open(day)
        sessions = self._regular_sessions(day)
        return sessions[0][0]

    def _mcx_open(self, day: dt.date) -> dt.time:
        found = self._day(self.calendar_segment, day)
        sessions = list(found.sessions) if found is not None and found.open else []
        if not sessions or getattr(sessions[0], "name", "") == "evening":
            return grid.MCX_ORIGIN
        return sessions[0].start

    def _bucket(self, moment: dt.datetime) -> dt.datetime:
        return grid.bucket_start(moment, self.timeframe, self._origin(moment.date()))

    def _minutes_of(self, sessions, day: dt.date) -> list[dt.datetime]:
        out = []
        for start, end in sessions:
            moment = dt.datetime.combine(day, start)
            stop = dt.datetime.combine(day, end) if end > start else dt.datetime.combine(day, dt.time.max)
            while moment < stop:
                out.append(moment)
                moment += MINUTE
        return out

    def _session_minutes(self, day: dt.date) -> list[dt.datetime]:
        return self._minutes_of(self._sessions(day), day)

    def _cash_sessions(self, segment: str, day: dt.date) -> list[tuple[dt.time, dt.time]]:
        cash = "BSE_EQ" if str(segment or "").startswith("BSE") else "NSE_EQ"
        found = self._day(cash, day)
        if found is not None:
            return [(s.start, s.end) for s in found.sessions] if found.open else []
        if not self._sessions(day):
            return []
        return list(REGULAR_SESSIONS[cash])

    def _spot_sessions(self, day: dt.date) -> list[tuple[dt.time, dt.time]]:
        if self.kind in ("index", "stock"):
            return self._cash_sessions(str(self._spot_key or "").split(":")[0], day)
        return self._sessions(day)

    def _spot_minutes(self, day: dt.date) -> list[dt.datetime]:
        return self._minutes_of(self._spot_sessions(day), day)

    def _day_starts(self, day: dt.date, minutes: list[dt.datetime]) -> list[dt.datetime]:
        if self.timeframe == 1:
            return list(minutes)
        return list(dict.fromkeys(self._bucket(m) for m in minutes))

    def _close_stamps(self, day: dt.date) -> list[dt.datetime]:
        return grid.close_stamps(self._spot_minutes(day), self.timeframe, self._origin(day))[1]

    def closes_candle(self, moment) -> bool:
        if self.timeframe <= 1:
            return True
        moment = as_moment(moment)
        opened = moment - dt.timedelta(minutes=self.timeframe - 1)
        if opened.date() != moment.date():
            return False
        if moment.date() != self._currentDay:
            return opened in set(self._day_starts(moment.date(), self._session_minutes(moment.date())))
        stamps = self._currentTimeStamps
        held = self._stamp_set
        if held is None or held[0] is not stamps:
            held = self._stamp_set = (stamps, frozenset(stamps))
        return opened in held[1]

    def set_currentTimestamps(self, date=None):
        day = as_day(date) if date else self._currentDay
        minutes = self._session_minutes(day)
        self._currentminTimestamps = minutes
        self._currentTimeStamps = self._day_starts(day, minutes)
        self._allTimeStamps = self._close_stamps(day)

    def _earlier_stamps(self, stamps: list[dt.datetime], needed: int) -> list[dt.datetime]:
        earlier = list(self._currentTradingDays or [])
        while len(stamps) < needed and earlier:
            stamps = self._close_stamps(earlier.pop()) + stamps
        return stamps

    def set_currentTradingDays(self, date=None):
        day = as_day(date) if date else self._currentDay
        self._currentTradingDays = [d for d in self.allTradingDays if d < day]

    def getDayTimeStamps(self, date=None):
        day = as_day(date) if date else self._currentDay
        return self._day_starts(day, self._spot_minutes(day))

    def getTradingDay(self, idx=-1):
        if idx == -1:
            return self._currentDay
        try:
            return self._currentTradingDays[idx]
        except IndexError:
            return None

    def getTimeStamp(self, idx):
        if idx == -1:
            return self._currentCandle
        stamps = stamps_through(self._allTimeStamps, self._currentCandle)
        if idx < 0:
            stamps = self._earlier_stamps(stamps, -idx)
        try:
            return stamps[idx]
        except IndexError:
            return None

    def _session_start_time(self, day):
        if self.kind == "mcx":
            return self._mcx_open(day)
        sessions = self._regular_sessions(day)
        return sessions[0][0]

    def _session_end_time(self, day):
        sessions = self._regular_sessions(day)
        return sessions[-1][1]

    def option_history(self):
        if self._option_history is None:
            from strategy.sdk.market.option_history import OptionHistory

            self._option_history = OptionHistory(self)
        return self._option_history

    @property
    def _metrics_underlying_name(self):
        return f"{self.symbolName}-I" if self.symbolName in MCX_CONTINUOUS else self.symbolName

    def get_day_start_datetime(self, date=None):
        day = as_day(date) if date else self._currentDay
        stamps = self.getDayTimeStamps(day)
        if stamps:
            return stamps[0]
        return dt.datetime.combine(day, self._session_start_time(day))

    def get_day_exit_datetime(self, date=None):
        day = as_day(date) if date else self._currentDay
        stamps = self.getDayTimeStamps(day)
        if len(stamps) >= 2:
            return stamps[-2]
        return stamps[-1] if stamps else None

    def getDayStartTime(self, openTime=None):
        day = as_day(self._currentDay)
        if openTime is None:
            openTime = self._session_start_time(day)
        elif isinstance(openTime, str):
            openTime = dt.time.fromisoformat(openTime)
        if not isinstance(openTime, dt.time):
            raise TypeError("openTime must be a time or ISO time string")
        if openTime.tzinfo is not None:
            raise ValueError("openTime must be a naive time in the engine's local timezone")
        return dt.datetime.combine(day, openTime)

    def getTimeSinceDayStart(self, openTime=None):
        now = self._currentCandle + MINUTE
        return max(now - self.getDayStartTime(openTime), dt.timedelta())

    def getMinutesSinceDayStart(self, openTime=None):
        return self.getTimeSinceDayStart(openTime).total_seconds() / 60.0

    def getDayEndTime(self, closeTime=None):
        day = as_day(self._currentDay)
        if closeTime is None:
            closeTime = self._session_end_time(day)
        elif isinstance(closeTime, str):
            closeTime = dt.time.fromisoformat(closeTime)
        if not isinstance(closeTime, dt.time):
            raise TypeError("closeTime must be a time or ISO time string")
        if closeTime.tzinfo is not None:
            raise ValueError("closeTime must be a naive time in the engine's local timezone")
        if closeTime in (dt.time(), dt.time.max):
            day += dt.timedelta(days=1)
            closeTime = dt.time()
        return dt.datetime.combine(day, closeTime)

    def getTimeToDayEnd(self, closeTime=None):
        now = self._currentCandle + MINUTE
        return max(self.getDayEndTime(closeTime) - now, dt.timedelta())

    def getMinutesToDayEnd(self, closeTime=None):
        return self.getTimeToDayEnd(closeTime).total_seconds() / 60.0

    def isHoliday(self, date=None):
        day = as_day(self._currentDay if date is None else date)
        return not self._is_open(day)

    def isNextDayHoliday(self, includeWeekends=True, date=None):
        if not isinstance(includeWeekends, bool):
            raise TypeError("includeWeekends must be a bool")
        day = as_day(self._currentDay if date is None else date) + dt.timedelta(days=1)
        if not includeWeekends:
            while day.weekday() >= 5:
                day += dt.timedelta(days=1)
        return self.isHoliday(day)

    def session_end(self, day) -> dt.datetime | None:
        day = as_day(day)
        sessions = self._sessions(day)
        if not sessions:
            return None
        end = sessions[-1][1]
        if end in (dt.time(), dt.time.max):
            return dt.datetime.combine(day + dt.timedelta(days=1), dt.time())
        return dt.datetime.combine(day, end)

    def expiry_cutoff(self, expiry_day) -> dt.datetime | None:
        day = as_day(expiry_day)
        end = self.session_end(day)
        if end is None:
            return None
        if self.kind == "index" and day >= INDEX_EXPIRY_STOP_FROM:
            end = min(end, dt.datetime.combine(day, INDEX_EXPIRY_STOP))
        return end - dt.timedelta(minutes=2)

    def intraday_cutoff(self, day) -> dt.datetime | None:
        end = self.session_end(day)
        return None if end is None else end - MINUTE

    def dailyCacheReset(self):
        pass

    def load_day(self, date=None):
        day = as_day(date) if date else self._currentDay
        if day != self._currentDay:
            self.set_day(day)
        if self.kind == "stock":
            expiries = self._option_expiries()
            if expiries:
                strikes = self.option_strikes(expiries[0])
                gaps = np.diff(np.asarray(strikes, dtype=float)) if len(strikes) > 1 else np.array([])
                gaps = gaps[gaps > 0]
                if len(gaps):
                    self.strikeDiff = float(np.min(gaps))

    def warm_day(self, date=None):
        day = as_day(date) if date else self._currentDay
        if self.kind == "delta" or day != self._currentDay:
            return 0
        if not self._sortedExp:
            self._list_expiries(day)
        listed = self._sortedExp or {}
        expiries = {e for name in ("weekly", "monthly") for e in listed.get(name) or () if e}
        for expiry in sorted(expiries):
            self.option_strikes(expiry)
        names = [self.symbolName, "INDIAVIX"]
        nearest = self._chain(min(expiries)) if expiries else None
        if nearest is not None and nearest.rows:
            row = nearest.rows[len(nearest.rows) // 2]
            names += [self.symbol_for(i.key) for i in (row.ce, row.pe) if i is not None]
        if self.kind == "mcx":
            names += [self.symbolName + suffix for suffix in CONTINUOUS_SUFFIXES[:2]]
        elif self.kind == "index":
            names += [self.getFutSymbol(0)] if listed.get("monthly") and listed["monthly"][0] else []
        for name in names:
            try:
                self.resolve(name)
            except (LookupError, ValueError):
                continue
        self.getLotSize()
        return len(expiries)

    def set_strikeDiff(self, date=None):
        if self.kind == "index":
            diff = STRIKE_DIFF.get(self.symbolName)
            if diff is None:
                expiries = self._option_expiries()
                if expiries:
                    chain = self._chain(expiries[0])
                    step = getattr(chain, "strike_step", None) if chain is not None else None
                    diff = float(step) if step is not None else None
                    if diff is not None and diff.is_integer():
                        diff = int(diff)
            self.strikeDiff = diff
        else:
            self.strikeDiff = None

    def _underlying_item(self):
        catalog = self._catalog()
        return catalog.underlying(self._root, self.segment, cash=self.segment in CASH_SEGMENTS)

    def _option_expiries(self) -> list[dt.date]:
        try:
            item = self._underlying_item()
        except LookupError:
            return []
        return [e.expiry for e in item.expiries.get("OPT", []) if e.expiry >= self._currentDay]

    def _monthly_option_expiries(self) -> list[dt.date]:
        try:
            item = self._underlying_item()
        except LookupError:
            return []
        return [e.expiry for e in item.expiries.get("OPT", []) if e.monthly and e.expiry >= self._currentDay]

    def _future_expiries(self) -> list[dt.date]:
        try:
            item = self._underlying_item()
        except LookupError:
            return []
        return [e.expiry for e in item.expiries.get("FUT", []) if e.expiry >= self._currentDay]

    def _dte(self, expiry, day=None) -> int | None:
        if not expiry:
            return None
        day = day or self._currentDay
        expiry = as_day(expiry)
        if expiry < day:
            return None
        count = sum(1 for d in self.allTradingDays if day < d <= expiry)
        if self.allTradingDays and expiry > self.allTradingDays[-1]:
            count += int(
                np.busday_count(self.allTradingDays[-1] + dt.timedelta(days=1), expiry + dt.timedelta(days=1))
            )
        return count

    def _dfe(self, previous, day=None) -> int | None:
        if not previous:
            return None if self.kind == "stock" else 0
        day = day or self._currentDay
        return sum(1 for d in self.allTradingDays if previous < d <= day)

    def _calendar_fallback(self, day: dt.date, instead: str) -> None:
        if self._expiry_source is None or self._expiry_warned == day:
            return
        self._expiry_warned = day
        listed_expiries.log.warning(
            "The market calendar has no previous expiries for %s on %s (or the backend didn't answer); "
            "using %s instead.",
            self.symbolName,
            day.isoformat(),
            instead,
        )

    def _calendar_previous(self, day: dt.date) -> tuple[dt.date | None, dt.date | None] | None:
        market = listed_expiries.CALENDAR_MARKETS.get(self.segment)
        if self._expiry_source is None or market is None:
            return None
        start = day - dt.timedelta(days=listed_expiries.LOOKBACK_DAYS)
        listed = self._expiry_source.listed(market, self._root, start, day, "OPTIONS")
        if listed is None:
            return None
        return listed_expiries.previous_dates(listed, day, self.kind)

    def _previous_expiries(self, day: dt.date) -> tuple[dt.date | None, dt.date | None]:
        if day in self._prev_expiry_cache:
            return self._prev_expiry_cache[day]
        found = self._calendar_previous(day)
        weekly, monthly = found or (None, None)
        if weekly is None or monthly is None:
            kept = self._kept_previous.get(day)
            if kept is None:
                kept = self._kept_previous[day] = self._kept_previous_expiries(day)
            kept_weekly, kept_monthly = kept
            weekly = kept_weekly if weekly is None else weekly
            monthly = kept_monthly if monthly is None else monthly
            self._calendar_fallback(day, "the instrument files kept on disk")
        if found is not None or self._expiry_source is None:
            self._prev_expiry_cache[day] = (weekly, monthly)
        return weekly, monthly

    def _kept_previous_expiries(self, day: dt.date) -> tuple[dt.date | None, dt.date | None]:
        weekly = monthly = None
        source = self._catalog_source
        kept = []
        if hasattr(source, "folder") and hasattr(source, "data_dir"):
            from core.catalog.instrument_catalog import kept_days

            kept = [d for d in kept_days(source.data_dir) if d < day][-10:]
        for kept_day in reversed(kept):
            try:
                catalog = source.get(kept_day)
                item = catalog.underlying(self._root, self.segment, cash=self.segment in CASH_SEGMENTS)
            except LookupError:
                continue
            expired = [e for e in item.expiries.get("OPT", []) if e.expiry <= day]
            if expired and weekly is None:
                weekly = expired[-1].expiry
            monthlies = [e.expiry for e in expired if e.monthly]
            if monthlies and monthly is None:
                monthly = monthlies[-1]
            if weekly is not None and monthly is not None:
                break
        return weekly, monthly

    def _quarterly(self) -> dt.date | None:
        for expiry in self._monthly_option_expiries():
            if expiry.month in (3, 6, 9, 12):
                return expiry
        return None

    def set_expiries(self, date=None):
        day = as_day(date) if date else self._currentDay
        if day != self._currentDay:
            self.set_day(day)
        self._list_expiries(day)
        self._fill_previous()

    def _list_expiries(self, day: dt.date) -> None:
        options = self._option_expiries()
        if self.kind == "mcx":
            monthly = last_per_month(options)
            weekly = list(monthly)
        else:
            weekly = [] if self._root in listed_expiries.MONTHLY_ONLY_INDICES else list(options)
            monthly = self._monthly_option_expiries()
        weekly = (weekly + [None] * 3)[:3]
        ranks = 3 if self.kind == "mcx" else 2
        monthly = (monthly + [None] * ranks)[:ranks]
        weekly_dte = [self._dte(e) for e in weekly]
        monthly_dte = [self._dte(e) for e in monthly]
        firsts = [v for v in (weekly_dte[0], monthly_dte[0]) if v is not None]
        if self.kind == "mcx" and options:
            firsts = [v for v in (self._dte(options[0]),) if v is not None]
        self._sortedExp = {
            "weekly": weekly,
            "monthly": monthly,
            "prev_weekly": None,
            "prev_monthly": None,
            "weekly_dte": weekly_dte,
            "monthly_dte": monthly_dte,
            "weekly_dfe": None,
            "monthly_dfe": None,
            "nearest_dte": min(firsts) if firsts else None,
        }
        self._expiries = [e for e in weekly if e is not None]
        self._prev_expiries = None
        self._previous_for = day

    def _fill_previous(self) -> None:
        day = self._previous_for
        if day is None or not self._sortedExp:
            return
        self._previous_for = None
        prev_weekly, prev_monthly = self._previous_expiries(day)
        self._sortedExp.update(
            prev_weekly=prev_weekly,
            prev_monthly=prev_monthly,
            weekly_dfe=self._dfe(prev_weekly),
            monthly_dfe=self._dfe(prev_monthly),
        )
        if self.kind == "stock":
            self._prev_expiries = [prev_monthly] if prev_monthly is not None else []
        else:
            self._prev_expiries = [e for e in (prev_weekly, prev_monthly) if e is not None]

    def nearest_dte(self, day) -> int | None:
        day = as_day(day)
        if day == self._currentDay and self._sortedExp:
            return self._sortedExp.get("nearest_dte")
        try:
            item = self._underlying_item()
        except LookupError:
            return None
        expiries = [e.expiry for e in item.expiries.get("OPT", []) if e.expiry >= day]
        return self._dte(expiries[0], day) if expiries else None

    def _stock_rank(self, expNo) -> int:
        if expNo is None:
            return 0
        if isinstance(expNo, bool) or not isinstance(expNo, (int, np.integer)) or not 0 <= expNo <= 2:
            raise ValueError("Stock monthly expNo must be 0, 1 or 2")
        return int(expNo)

    def _default_expiry(self, expType):
        if expType is not None:
            return expType
        return "monthly" if self.kind == "stock" else "weekly"

    def getExpiry(self, expType=None, expNo=None):
        expType = self._default_expiry(expType)
        if self.kind == "stock":
            if expType != "monthly":
                raise ValueError("Stock F&O supports expType='monthly' only")
            rank = self._stock_rank(expNo)
            expiries = self._option_expiries()
            if len(expiries) <= rank:
                raise LookupError(
                    f"No monthly option rank {rank} for {self.symbolName} on {self._currentDay}"
                )
            return expiries[rank]
        if expType == "quarterly":
            expiry = self._quarterly()
            if expiry is None:
                raise LookupError(
                    f"Quarterly options data unavailable for {self.symbolName} on {self._currentDay}"
                )
            return expiry
        if not self._sortedExp:
            self._list_expiries(self._currentDay)
        if not self._sortedExp:
            return False
        if self.kind == "mcx" and expType == "weekly":
            expType = "monthly"
        expNo = expNo if expNo is not None else 0
        expiries = self._sortedExp.get(expType, [])
        if not expiries or expNo >= len(expiries):
            return False
        return expiries[expNo]

    def getPrevExpiry(self, expType=None):
        expType = self._default_expiry(expType)
        if self.kind == "stock" and expType != "monthly":
            raise ValueError("Stock F&O supports expType='monthly' only")
        if expType == "quarterly":
            return None
        if not self._sortedExp:
            return False
        self._fill_previous()
        return self._sortedExp.get(f"prev_{expType}")

    def calculateDTE(self, expType=None, expNo=None):
        expType = self._default_expiry(expType)
        if self.kind == "stock" or expType == "quarterly":
            return self._dte(self.getExpiry(expType, expNo))
        if not self._sortedExp:
            return None
        if self.kind == "mcx" and expType == "weekly":
            expType = "monthly"
        values = self._sortedExp.get(f"{expType}_dte", [])
        expNo = expNo if expNo is not None else 0
        if expNo >= len(values):
            return None
        return values[expNo]

    def calculateDFE(self, expType=None):
        expType = self._default_expiry(expType)
        if self.kind == "stock" and expType != "monthly":
            raise ValueError("Stock F&O supports expType='monthly' only")
        if expType == "quarterly" or not self._sortedExp:
            return None
        self._fill_previous()
        if self.kind == "mcx" and expType == "weekly":
            expType = "monthly"
        return self._sortedExp.get(f"{expType}_dfe")

    def future_expiry(self, expNo=0):
        rank = self._stock_rank(expNo) if self.kind == "stock" else int(expNo or 0)
        expiries = self._future_expiries()
        if len(expiries) <= rank:
            raise LookupError(f"No monthly FUT rank {rank} for {self.symbolName} on {self._currentDay}")
        return expiries[rank]

    def getFutSymbol(self, expNo=0):
        if self.kind == "mcx":
            return self.symbolName + "-" + "I" * (expNo + 1)
        expiry = self.future_expiry(expNo) if self.kind == "stock" else self.getExpiry("monthly", expNo=expNo)
        return self.symbolName + expiry.strftime("%d%b%y").upper() + "FUT"

    def getFutSymbolKey(self, expNo=0):
        expiry = self.future_expiry(expNo) if self.kind == "stock" else self.getExpiry("monthly", expNo=expNo)
        if not expiry:
            return None
        return f"{expiry.strftime('%Y%m%d')}_FUT"

    def getLotSize(self):
        if self.kind == "stock":
            expiries = self._future_expiries() or self._option_expiries()
            if expiries:
                lot = self.contract_lot_size(self.symbolName + expiries[0].strftime("%d%b%y").upper() + "FUT")
                if lot:
                    return lot
        try:
            item = self._underlying_item()
            return item.lot_size or self._lot_size
        except LookupError:
            return self._lot_size

    def getMultiplier(self):
        return self.getLotSize()

    def contract_lot_size(self, symbol):
        try:
            return self.resolve(symbol).lot_size
        except LookupError:
            return None

    def _getExpiryFromSymbol(self, symbol):
        if not symbol or not str(symbol).startswith(self.symbolName):
            return None
        symbol = str(symbol)
        parts = symbol.split("_")
        if len(parts) == 3 and parts[0] == self.symbolName and parts[1] == "ATM":
            try:
                return dt.datetime.strptime(parts[2], "%Y%m%d").date()
            except ValueError:
                return None
        if symbol.endswith("FUT"):
            text = symbol[len(self.symbolName) : -3]
            if len(text) == 7:
                return parse_expiry(text)
        if symbol[-2:] in ("CE", "PE"):
            body = symbol[len(self.symbolName) : -2]
            if len(body) >= 7:
                return parse_expiry(body[:7])
        return None

    def _ranked_future(self, root: str, rank: int):
        catalog = self._catalog()
        try:
            futures = catalog.futures(root, self.segment if root == self._root else None)
        except LookupError:
            return None
        live = [f for f in futures if f.expiry is not None and f.expiry >= self._currentDay]
        return live[rank] if rank < len(live) else None

    def resolve(self, symbol):
        text = str(symbol or "").strip().upper()
        if not text:
            raise LookupError("Give a symbol to look up.")
        found = self._resolved.get(text)
        if found is not None:
            return found
        found = self._lookup(text)
        if found is None:
            raise LookupError(f"{symbol} isn't a known instrument on {self._currentDay.isoformat()}.")
        self._resolved[text] = found
        self._keys.setdefault(found.key, text)
        return found

    def _lookup(self, text: str):
        if DERIVED_NAME.fullmatch(text):
            return None
        catalog = self._catalog()
        if ":" in text:
            return catalog.get(text)
        if text == self.symbolName:
            if self.kind == "mcx":
                return self._ranked_future(self._root, 0)
            return catalog.get(self._spot_key) if self._spot_key else None
        match = CONTINUOUS.fullmatch(text)
        if match:
            return self._ranked_future(
                self._root if match["root"] == self.symbolName else match["root"], len(match["rank"]) - 1
            )
        for pattern, kind in ((OPTION, "opt"), (FUTURE, "fut")):
            match = pattern.fullmatch(text)
            if match is None:
                continue
            root = match["root"]
            if text.startswith(self.symbolName) and self._own_contract(text):
                root = self._root
            expiry = parse_expiry(match["expiry"])
            if expiry is None:
                continue
            segment = self.segment if root == self._root and self.segment in FO_SEGMENTS else None
            try:
                if kind == "opt":
                    return catalog.resolve(
                        root, match["side"], segment=segment, expiry=expiry, strike=Decimal(match["strike"])
                    )
                return catalog.resolve(root, "FUT", segment=segment, expiry=expiry)
            except LookupError:
                return None
        text = REFERENCE_NAMES.get(text, text)
        for segment in SPOT_SEGMENTS:
            try:
                return catalog.resolve_symbol(text, segment)
            except (LookupError, ValueError):
                continue
        return None

    def _own_contract(self, text: str) -> bool:
        body = text[len(self.symbolName) :]
        return bool(re.fullmatch(r"\d{2}[A-Z]{3}\d{2}(\d+(\.\d+)?(CE|PE)|FUT)", body))

    def symbol_for(self, key: str) -> str | None:
        key = str(key or "").strip().upper()
        if key in self._keys:
            return self._keys[key]
        if key and key == self._spot_key:
            return self.symbolName
        instrument = self._catalog().get(key) if key else None
        if instrument is None:
            return None
        root = self.symbolName if instrument.name == self._root else instrument.name.upper()
        kind = instrument.instrument_type
        if kind in ("CE", "PE"):
            text = f"{root}{instrument.expiry:%d%b%y}".upper() + strike_text(instrument.strike) + kind
        elif kind == "FUT":
            text = f"{root}{instrument.expiry:%d%b%y}FUT".upper()
        else:
            text = instrument.name.upper()
            text = REFERENCE_SYMBOLS.get(text, text)
        self._keys[key] = text
        return text

    def _key_of(self, symbol) -> tuple[str, Any] | None:
        try:
            instrument = self.resolve(symbol)
        except LookupError:
            return None
        return instrument.key, instrument

    def _redis_call(self, build):
        if self._redis is None:
            return None
        try:
            return build(self._redis)
        except read_failures():
            self._read_errors += 1
            return None

    def _tail_start(self, series, retry_at, read=-1):
        start = max(series.last(), read) + 1
        checked = series.checked
        if (
            isinstance(checked, tuple)
            and checked[0] == self._currentCandle
            and self._currentCandle is not None
        ):
            start = min(start, ist_ms(self._currentCandle))
        if retry_at is not None and retry_at not in series:
            start = min(start, retry_at)
        return start

    def _load(self, store, prefix_key, decode, row_of, keys, day, *, retry_at=None):
        today = day == self._currentDay
        checked = (self._currentCandle, self._minute_ready) if today else True
        full, tail = [], []
        for key in keys:
            series = store.get((key, day))
            if series is None:
                series = store[(key, day)] = (
                    _CandleSeries() if store is self._bars else _Series(len(GREEK_COLUMNS))
                )
                full.append(key)
            elif today and series.checked != checked and not series.complete:
                tail.append(key)
            elif not series.complete and series.checked is None:
                if not today:
                    store[(key, day)] = _CandleSeries() if store is self._bars else _Series(len(GREEK_COLUMNS))
                full.append(key)
        if not today and full and self._earlier(full, [day]):
            full = []
        if not today and full:
            reader = earlier_days.candles if store is self._bars else earlier_days.greeks
            rows = reader(self.data_dir, day, full)
            for key in full:
                series = store[(key, day)]
                items = rows.get(key, ())
                series.reserve(len(series) + len(items))
                for item in items:
                    series.put(int(item[0]), tuple(item[1:]))
                if items:
                    series.complete = True
            full = [key for key in full if not store[(key, day)].complete]
        if full or tail:
            spans = []
            for key in tail:
                read = self._bars_read.get((key, day), -1) if store is self._bars else -1
                start = self._tail_start(store[(key, day)], retry_at, read)
                spans.append((key, start, "+inf"))
                bars = self._bars.get((key, day)) if store is self._greeks else None
                if bars is not None:
                    spans += [(key, *span) for span in _gap_spans(bars, store[(key, day)], start)]

            def fetch(redis):
                pipe = redis.pipeline(transaction=False)
                for key in full:
                    pipe.zrange(prefix_key(day, key), 0, -1)
                for key, low, high in spans:
                    pipe.zrangebyscore(prefix_key(day, key), low, high)
                return pipe.execute()

            results = self._redis_call(fetch)
            if results is not None:
                bars = store is self._bars
                for key, rows in zip(full + [span[0] for span in spans], results, strict=False):
                    series = store[(key, day)]
                    if not series and rows:
                        series.reserve(len(rows))
                    for payload in rows or ():
                        for record in decode(payload):
                            if bars:
                                if record.minute > self._bars_read.get((key, day), -1):
                                    self._bars_read[(key, day)] = record.minute
                                if not _has_trade(record):
                                    continue
                            series.put(record.minute, row_of(record))
            for key in full + tail:
                series = store[(key, day)]
                if today:
                    if results is not None:
                        series.checked = checked
                elif self._history is None:
                    series.checked = True
                    series.complete = True
                else:
                    series.checked = None
        return [store[(key, day)] for key in keys]

    def _earlier(self, keys, days) -> bool:
        if self._history is None or not keys or not days:
            return False
        found = self._history.read(keys, min(days), max(days))
        if found is None:
            return False
        for records, store, row_of, make_series in (
            (found[0], self._bars, _candle_row, _CandleSeries),
            (found[1], self._greeks, _greek_row, lambda: _Series(len(GREEK_COLUMNS))),
        ):
            fresh = {}
            for key in keys:
                for day in days:
                    item = store.get((key, day))
                    if item is None:
                        item = store[(key, day)] = make_series()
                    fresh[(key, day)] = item
            for record in records:
                item = fresh.get((record.key, candle_day(record.minute)))
                if item is not None:
                    item.put(record.minute, row_of(record))
            for item in fresh.values():
                item.complete = True
                item.checked = True
        return True

    def _cached(self, key, day, option: bool) -> bool:
        bars = self._bars.get((key, day))
        if bars is None or not bars.complete:
            return False
        if not option:
            return True
        greeks = self._greeks.get((key, day))
        return greeks is not None and greeks.complete

    def _candles(self, keys, day) -> list[_CandleSeries]:
        return self._load(self._bars, bar_key, decode_candles, _candle_row, keys, day)

    def _greek_rows(self, keys, day) -> list[_Series]:
        retry_at = None
        current = self._currentCandle
        if day == self._currentDay and current is not None:
            minute = ist_ms(current)
            if self._greeks_pending(minute):
                retry_at = minute
        found = self._load(self._greeks, greeks_key, decode_greeks, _greek_row, keys, day, retry_at=retry_at)
        if retry_at is not None:
            for series in found:
                if retry_at not in series:
                    series.checked = False
        return found

    def _rows_at(self, keys, day, target, *, exact=False, greeks=False):
        if self._redis is None or day != self._currentDay:
            series = self._greek_rows(keys, day) if greeks else self._candles(keys, day)
            return [rows.row_with_minute(target, exact=exact) for rows in series]
        store = self._greeks if greeks else self._bars
        checked = (self._currentCandle, self._minute_ready)
        keep = not (greeks and self._greeks_pending(target))
        cache = self._point_cache
        found, wanted = {}, []
        for key in dict.fromkeys(keys):
            entry = (greeks, key, target, exact)
            if entry in cache:
                found[key] = cache[entry]
                continue
            series = store.get((key, day))
            if series is not None and (series.complete or series.checked == checked):
                found[key] = series.row_with_minute(target, exact=exact)
            else:
                wanted.append(key)
        if wanted:
            prefix, decode, row_of = (
                (greeks_key, decode_greeks, _greek_row) if greeks else (bar_key, decode_candles, _candle_row)
            )

            def fetch(redis):
                pipe = redis.pipeline(transaction=False)
                for key in wanted:
                    if exact:
                        pipe.zrangebyscore(prefix(day, key), target, target)
                    else:
                        pipe.zrevrangebyscore(prefix(day, key), target, "-inf", start=0, num=1)
                return pipe.execute()

            results = self._redis_call(fetch)
            replies = list(results or ())
            replies += [None] * (len(wanted) - len(replies))
            untraded = []
            for key, payloads in zip(wanted, replies, strict=False):
                best = None
                skipped = False
                for payload in payloads or ():
                    for record in decode(payload):
                        minute = record.minute
                        if minute > target or (exact and minute != target):
                            continue
                        if not greeks and not _has_trade(record):
                            skipped = True
                            continue
                        if best is None or minute >= best[0]:
                            best = (minute, row_of(record))
                if skipped and not exact and best is None:
                    untraded.append(key)
                    continue
                found[key] = best
                if results is not None and keep:
                    cache[(greeks, key, target, exact)] = best
            if untraded:
                for key, series in zip(untraded, self._candles(untraded, day), strict=True):
                    found[key] = series.row_with_minute(target, exact=False)
        return [found[key] for key in keys]

    def getCandlePosition(self, position=None):
        return self._currentCandle

    def _payload(self, instrument, row, greek, moment, *, pending: bool = False) -> dict:
        open_, high, low, close, volume, oi = row
        out = {"open": _f32(open_), "high": _f32(high), "low": _f32(low), "close": _f32(close)}
        number = _number(oi) if oi is not None else None
        out["oi"] = _f32(number * self._oi_scale(instrument)) if number is not None else 0.0
        out["volume"] = _whole(volume)
        if instrument.instrument_type in ("CE", "PE"):
            if greek is not None or not pending:
                greek = self._present_greek(instrument.instrument_type, greek)
            if greek is not None:
                iv, delta, gamma, theta, vega = greek
                for name, value in (
                    ("gamma", gamma),
                    ("theta", theta),
                    ("iv", iv),
                    ("vega", vega),
                    ("delta", delta),
                ):
                    number = _number(value)
                    if number is not None:
                        out[name] = _f32(number)
            if instrument.strike is not None:
                out["strike"] = _f32(instrument.strike)
        out["datetime"] = moment
        return out

    def _oi_scale(self, instrument) -> float:
        return 1

    def _present_greek(self, option_type, greek):
        if self.kind == "delta":
            return greek
        values = [_number(v) for v in greek] if greek is not None else [None] * 5
        iv, delta, gamma, theta, vega = values
        iv = 0.0 if iv is None else round(abs(iv), 4)
        delta = 0.0 if delta is None else round(abs(delta), 4)
        gamma = 0.0 if gamma is None else round(abs(gamma), 6)
        theta = 0.0 if theta is None else round(abs(theta), 2)
        vega = 0.0 if vega is None else round(abs(vega), 2)
        if self.kind == "stock":
            delta = -delta if option_type == "PE" else delta
            theta = -theta
        return (iv, delta, gamma, theta, vega)

    def _greek_at(self, key: str, day: dt.date, ms: int):
        series = self._greek_rows([key], day)[0]
        return series.row_at(ms)

    def _visible(self, minute: dt.datetime) -> str | None:
        current = self._currentCandle
        if current is None:
            return "full"
        if minute.date() != current.date():
            return None
        if minute <= current:
            return "full"
        return None

    def _minute_point(self, key, instrument, series, moment, target, option):
        day = naive_ist(target).date()
        found = series.row_with_minute(target, exact=True)
        if found is None:
            if self.kind == "stock":
                if key == self._spot_key:
                    return {}
                found = series.row_with_minute(target, exact=False)
                if found is None:
                    return None
                moment = naive_ist(found[0])
            else:
                found = series.row_with_minute(target, exact=False)
                if found is None:
                    return None
        ms, row = found
        pending = self._greeks_pending(target)
        greek = self._greek_at(key, day, target if pending else ms) if option else None
        return self._payload(instrument, row, greek, moment, pending=pending)

    def _point(self, symbol, moment: dt.datetime, timeframe: int):
        found = self._key_of(symbol)
        if found is None:
            return None
        key, instrument = found
        minute = moment.replace(second=0, microsecond=0)
        visible = self._visible(minute)
        if visible is None:
            return None
        day = minute.date()
        target = ist_ms(minute)
        option = instrument.instrument_type in ("CE", "PE")
        pending = self._greeks_pending(target)
        series = self._candles([key], day)[0]
        if timeframe <= 1:
            return self._minute_point(key, instrument, series, moment, target, option)
        opened = ist_ms(grid.bucket_start(minute, timeframe, self._origin(day)))
        window = series.between(opened, target)
        if not window:
            if self.kind == "stock":
                return self._minute_point(key, instrument, series, moment, target, option)
            found = series.row_with_minute(target, exact=False)
            if found is None:
                return None
            ms, row = found
            greek = self._greek_at(key, day, target if pending else ms) if option else None
            return self._payload(instrument, row, greek, moment, pending=pending)
        merged = _merged([row for _, row in window])
        greek = self._greek_at(key, day, target if pending else window[-1][0]) if option else None
        return self._payload(instrument, merged, greek, moment, pending=pending)

    def getTimestampData(self, symbol=None, position=None, ts=None, timeframe=None):
        timeframe = self.timeframe if not timeframe else timeframe
        if not ts:
            ts = self.getCandlePosition(position)
        if not ts:
            return None
        moment = as_moment(ts)
        if symbol is None or moment is None or self._dayPending:
            return {}
        cache_key = (str(symbol), moment, timeframe)
        if cache_key in self._quote_cache:
            return dict(self._quote_cache[cache_key])
        try:
            result = self._point(symbol, moment, int(timeframe))
        except (TypeError, ValueError):
            result = None
        result = result or {}
        if not self._greeks_pending(ist_ms(moment)) or (
            result and (result.get("strike") is None or result.get("delta") is not None)
        ):
            self._quote_cache[cache_key] = result
        return dict(result)

    def getCurrentData(self, symbol=None, position=None):
        ts = self.getCandlePosition(position)
        if not ts:
            return None
        if self._dayPending:
            return {}
        field = "close"
        if not symbol:
            data = self._snapshot(ts, None, keys="raw")
            return {name: payload[field] for name, payload in data.items() if field in payload}
        data = self.getTimestampData(symbol=symbol, position=position, timeframe=1)
        return {symbol: data[field]} if data else {}

    def _universe_entries(self) -> list[tuple[str, str, Any]]:
        day = self._currentDay
        cached = getattr(self, "_universe_cache", None)
        if cached is not None and cached[0] == day:
            return cached[1]
        entries: list[tuple[str, str, Any]] = []

        def add(name, raw, instrument):
            if instrument is not None and name:
                entries.append((name, raw, instrument))

        def spot(name):
            try:
                add(name, name, self.resolve(name))
            except LookupError:
                pass

        def continuous(root):
            for rank, suffix in enumerate(CONTINUOUS_SUFFIXES):
                future = self._ranked_future(self._root if root == self.symbolName else root, rank)
                add(f"{root}{suffix}", f"{root}{suffix}", future)

        if self.kind == "index":
            for name in (*STRIKE_DIFF, *INDEX_SNAPSHOT_SPOTS):
                spot(name)
            for name in STRIKE_DIFF:
                continuous(name)
        elif self.kind == "stock":
            for name in (self.symbolName, *STOCK_SNAPSHOT_SPOTS):
                spot(name)
        elif self.kind == "mcx":
            continuous(self.symbolName)
        if self.kind in ("index", "stock"):
            try:
                futures = self._catalog().futures(self._root, self.segment)
            except LookupError:
                futures = []
            for future in futures:
                if future.expiry is not None and future.expiry >= day:
                    add(self.symbol_for(future.key), f"{future.expiry:%Y%m%d}_FUT", future)
        try:
            item = self._underlying_item()
            expiries = sorted({e.expiry for e in item.expiries.get("OPT", []) if e.expiry >= day})
        except LookupError:
            expiries = []
        for expiry in expiries:
            chain = self._chain(expiry)
            if chain is None:
                continue
            for row in chain.rows:
                for side, instrument in (("CE", row.ce), ("PE", row.pe)):
                    if instrument is not None:
                        raw = f"{expiry:%Y%m%d}_{strike_text(row.strike)}_{side}"
                        add(self.symbol_for(instrument.key), raw, instrument)
        seen = set()
        unique = []
        for entry in entries:
            if entry[0] not in seen:
                seen.add(entry[0])
                unique.append(entry)
        self._universe_cache = (day, unique)
        return unique

    def _universe(self) -> list[str]:
        return [name for name, _, _ in self._universe_entries()]

    def _exact_rows(self, keys: list[str], day: dt.date, target: int, options: set[str]):
        if self._redis is None or day != self._currentDay:
            series = dict(zip(keys, self._candles(keys, day), strict=True))
            option_keys = [k for k in keys if k in options]
            greeks = dict(zip(option_keys, self._greek_rows(option_keys, day), strict=True))
            rows = {k: series[k].row_at(target) for k in keys}
            return (
                {k: v for k, v in rows.items() if v is not None},
                {k: greeks[k].row_at(target) for k in option_keys},
            )
        rows, greeks, wanted, wanted_greeks = {}, {}, [], []
        checked = (self._currentCandle, self._minute_ready)
        for key in keys:
            series = self._bars.get((key, day))
            if series is not None and (series.complete or series.checked == checked):
                row = series.row_at(target)
                if row is not None:
                    rows[key] = row
            else:
                wanted.append(key)
            if key in options:
                found = self._greeks.get((key, day))
                if found is not None and (found.complete or found.checked == checked):
                    greeks[key] = found.row_at(target)
                else:
                    wanted_greeks.append(key)

        def fetch(redis):
            pipe = redis.pipeline(transaction=False)
            for key in wanted:
                pipe.zrangebyscore(bar_key(day, key), target, target)
            for key in wanted_greeks:
                pipe.zrangebyscore(greeks_key(day, key), target, target)
            return pipe.execute()

        found = self._redis_call(fetch) if wanted or wanted_greeks else []
        for index, payloads in enumerate(found or []):
            if index < len(wanted):
                for payload in payloads or ():
                    for record in decode_candles(payload):
                        if record.minute == target and _has_trade(record):
                            rows[wanted[index]] = _candle_row(record)
            else:
                for payload in payloads or ():
                    for record in decode_greeks(payload):
                        if record.minute == target:
                            greeks[wanted_greeks[index - len(wanted)]] = _greek_row(record)
        return rows, greeks

    def _universe_snapshot(self, moment: dt.datetime, keys: str) -> dict:
        entries = self._universe_entries()
        target = ist_ms(moment)
        pending = self._greeks_pending(target)
        options = {inst.key for _, _, inst in entries if inst.instrument_type in ("CE", "PE")}
        rows, greeks = self._exact_rows(
            list(dict.fromkeys(inst.key for _, _, inst in entries)), moment.date(), target, options
        )
        out = {}
        for name, raw, instrument in entries:
            row = rows.get(instrument.key)
            if row is None:
                continue
            payload = self._payload(instrument, row, greeks.get(instrument.key), moment, pending=pending)
            payload.pop("datetime", None)
            out[raw if keys == "raw" else name] = payload
        return out

    def option_universe(self, ts, expiries) -> dict | None:
        if self.kind == "delta":
            return None
        names = [self.symbolName, self.underlyingName, self._metrics_underlying_name]
        for expiry in dict.fromkeys(expiries):
            chain = self._chain(expiry)
            if chain is None:
                continue
            for row in chain.rows:
                for instrument in (row.ce, row.pe):
                    if instrument is not None:
                        names.append(self.symbol_for(instrument.key))
        return self._snapshot(ts, [n for n in dict.fromkeys(names) if n], exact=True)

    def _snapshot(self, ts, symbols, exact=None, keys="names") -> dict:
        moment = as_moment(ts)
        if moment is None:
            return {}
        minute = moment.replace(second=0, microsecond=0)
        visible = self._visible(minute)
        if visible is None:
            return {}
        if not symbols:
            return self._universe_snapshot(minute, keys)
        exact = False if exact is None else exact
        resolved = {}
        for name in symbols:
            found = self._key_of(name)
            if found is not None:
                resolved[name] = found
        day = minute.date()
        target = ist_ms(minute)
        pending = self._greeks_pending(target)
        keys_ = [key for key, _ in resolved.values()]
        series = dict(zip(keys_, self._candles(keys_, day), strict=True))
        options = [key for key, inst in resolved.values() if inst.instrument_type in ("CE", "PE")]
        greeks = dict(zip(options, self._greek_rows(options, day), strict=True))
        out = {}
        for name, (key, instrument) in resolved.items():
            found = series[key].row_with_minute(target, exact=exact)
            if found is None:
                continue
            ms, row = found
            greek = greeks[key].row_at(target if pending else ms) if key in greeks else None
            payload = self._payload(instrument, row, greek, moment, pending=pending)
            payload.pop("datetime", None)
            out[name] = payload
        return out

    def getMultiData(self, ts=None, position=None, symbols=None):
        if isinstance(symbols, str):
            symbols = [symbols] if symbols else []
        if not ts:
            ts = self.getCandlePosition(position)
        if not ts or self._dayPending:
            return {}
        return self._snapshot(ts, symbols or None)

    def last_price(self, symbol) -> float | None:
        found = self._key_of(symbol)
        if found is None:
            return None
        key, _ = found
        series = self._candles([key], self._currentDay)[0]
        return series.field_at(series.last(), 3)

    def _chain(self, expiry):
        expiry = as_day(expiry)
        if expiry not in self._chains:
            try:
                self._chains[expiry] = self._catalog().chain(self._root, expiry, self.segment)
            except (LookupError, ValueError):
                self._chains[expiry] = None
        return self._chains[expiry]

    def option_strikes(self, expiry) -> list[float]:
        expiry = as_day(expiry)
        if expiry not in self._strikes:
            chain = self._chain(expiry)
            self._strikes[expiry] = (
                sorted(float(row.strike) for row in chain.rows) if chain is not None else []
            )
        return self._strikes[expiry]

    def clamp_to_now(self, moment: dt.datetime | None) -> dt.datetime | None:
        current = self._currentCandle
        if moment is None:
            return current
        moment = moment.replace(second=0, microsecond=0)
        if current is not None and moment.date() == current.date() and moment > current:
            return current
        return moment

    def traded_strikes(self, expiry, timestamp=None) -> list[float]:
        chain = self._chain(expiry)
        current = self.clamp_to_now(as_moment(timestamp))
        if chain is None or current is None:
            return []
        day = current.date()
        if day == self._currentDay and current == self._currentCandle:
            known = self._traded.setdefault(as_day(expiry), set())
        else:
            known = set()
        legs = [
            (float(row.strike), instrument.key)
            for row in chain.rows
            for instrument in (row.ce, row.pe)
            if instrument is not None and float(row.strike) not in known
        ]
        found = self._rows_at([key for _, key in legs], day, ist_ms(current)) if legs else []
        known.update(strike for (strike, _), point in zip(legs, found, strict=True) if point is not None)
        strikes = {float(row.strike) for row in chain.rows}
        return sorted(known & strikes)

    def chain_closes(self, expiry, moment, exact=False, field="close") -> dict[float, dict[str, float]]:
        chain = self._chain(expiry)
        if chain is None or moment is None:
            return {}
        legs = []
        for row in chain.rows:
            for side, instrument in (("CE", row.ce), ("PE", row.pe)):
                if instrument is not None:
                    legs.append((float(row.strike), side, instrument.key))
        target = ist_ms(moment)
        points = self._rows_at([key for _, _, key in legs], moment.date(), target, exact=exact)
        index = CANDLE_COLUMNS.index(field)
        out: dict[float, dict[str, float]] = {}
        for (strike, side, _), point in zip(legs, points, strict=True):
            if point is not None:
                out.setdefault(strike, {})[side] = point[1][index]
        return out

    def _selection(self, exp, premium, side, approximate, ts, by):
        moment = self.clamp_to_now(as_moment(ts))
        if isinstance(exp, dict):
            exp = self.getExpiry(expType=exp["expType"], expNo=exp["expNo"])
        if not exp:
            return False
        chain = self._chain(exp)
        if chain is None:
            return False
        instruments = [row.ce if side == "CE" else row.pe for row in chain.rows]
        instruments = [i for i in instruments if i is not None]
        keys = [i.key for i in instruments]
        day = moment.date()
        target = ist_ms(moment)
        pending = self._greeks_pending(target)
        closes = self._rows_at(keys, day, target)
        greeks = [None] * len(keys)
        if by == "delta":
            greeks = self._rows_at(keys, day, target, exact=pending, greeks=True)
        candidates, values = [], []
        for instrument, close, greek in zip(instruments, closes, greeks, strict=True):
            if close is None:
                continue
            if by == "delta":
                value = _number(greek[1][1]) if greek is not None else None
                if value is not None and self.kind != "delta":
                    value = round(abs(value), 4)
            else:
                value = close[1][3]
            if value is None:
                continue
            candidates.append(instrument)
            values.append(abs(_f32(value)) if self.kind != "delta" else abs(value))
        if not candidates:
            return False
        order = sorted(range(len(candidates)), key=lambda i: strike_text(candidates[i].strike))
        candidates = [candidates[i] for i in order]
        values = [values[i] for i in order]
        values = np.asarray(values, dtype=float)
        wanted = abs(premium)
        keep = None
        if approximate == ">":
            keep = values > wanted
        elif approximate == "<":
            keep = values < wanted
        if keep is not None and keep.any():
            candidates = [c for c, k in zip(candidates, keep, strict=True) if k]
            values = values[keep]
        chosen = candidates[int(np.argmin(np.abs(values - wanted)))]
        return self.symbol_for(chosen.key)

    def _strikeBasedonPremium(self, exp, premium, side, approximate="near", ts=None):
        return self._selection(exp, premium, side, approximate, ts, "close")

    def _strikeBasedonDelta(self, exp, premium, side, approximate="near", ts=None):
        return self._selection(exp, premium, side, approximate, ts, "delta")

    def _strikeBasedonMoneyness(self, exp, at, side):
        pass

    def _daily_frame(self, symbol: str | None):
        name = (symbol or self.symbolName or "").upper()
        if self.kind == "mcx":
            return self._continuous_daily()
        if self.kind == "index" and name not in INDICES:
            return None
        if self.kind == "stock" and name != (self.symbolName or "").upper():
            return None
        if self.kind not in ("index", "stock"):
            return None
        day = self._currentDay
        cached = self._daily.get(name)
        if cached is not None and cached[0] == day:
            frame = cached[1]
            if (frame is not None and not frame.is_empty()) or monotonic() - cached[2] < DAILY_RETRY:
                return frame
        frame = self._daily_read(name)
        self._daily = {k: v for k, v in self._daily.items() if v[0] == day}
        self._daily[name] = (day, frame, monotonic())
        return frame

    def _daily_read(self, name: str) -> pl.DataFrame | None:
        if self._history is None:
            return None
        key = self.underlying_key if self.kind == "stock" else None
        frame, error = earlier_days.daily(
            self._history.transport,
            self._currentDay - dt.timedelta(days=1),
            key=key,
            underlying=None if key else name,
        )
        if error is not None:
            if not self._daily_failing:
                log.warning("Daily candles for %s aren't available from the history service (%s)", name, error)
            self._daily_failing = True
            return None
        self._daily_failing = False
        return frame

    def _continuous_daily(self) -> pl.DataFrame | None:
        day = self._currentDay
        if self._mcx_daily is not None and self._mcx_daily[0] == day:
            return self._mcx_daily[1]
        frame = None
        days = self._trading_days_since(self._earliest_day(SPOT_HISTORY_DAYS), SPOT_HISTORY_DAYS)
        found = self._key_of(self.symbolName) if days else None
        continuous = self._continuous_of(self.symbolName)
        if found is not None:
            import polars as pl

            key, instrument = found
            data = self._frame(key, instrument, days, 1, continuous)
            minutes = data.to_polars() if data is not None else None
            if minutes is not None and not minutes.is_empty():
                frame = (
                    minutes.filter(pl.col("datetime").dt.date() < day)
                    .group_by(pl.col("datetime").dt.date().alias("date"))
                    .agg(
                        pl.col("open").first(),
                        pl.col("high").max(),
                        pl.col("low").min(),
                        pl.col("close").last(),
                        pl.col("volume").sum(),
                    )
                    .sort("date")
                )
        if self.continuous_resolved(continuous, days):
            self._mcx_daily = (day, frame)
        return frame

    def getDailyData(self, symbol: str | None = None):
        return self._daily_frame(symbol)

    def _minute_daily(self, symbol) -> pl.DataFrame | None:
        found = self._key_of(symbol)
        if found is None:
            return None
        key, instrument = found
        days = [
            d
            for d in self._trading_days_since(self._earliest_day(SPOT_HISTORY_DAYS), SPOT_HISTORY_DAYS)
            if d < self._currentDay
        ]
        data = self._frame(key, instrument, days, 1, self._continuous_of(symbol)) if days else None
        if data is None or data.is_empty():
            return None
        import polars as pl

        minutes = data.to_polars(end=dt.datetime.combine(self._currentDay, dt.time()) - MINUTE)
        if minutes.is_empty():
            return None
        return (
            minutes.group_by(pl.col("datetime").dt.truncate("1d").alias("datetime"))
            .agg(
                pl.col("open").first(),
                pl.col("high").max(),
                pl.col("low").min(),
                pl.col("close").last(),
                pl.col("volume").sum(),
                pl.col("oi").last(),
            )
            .sort("datetime")
            .with_columns(pl.col("datetime") + dt.timedelta(hours=23, minutes=59))
        )

    def _daily_candles(self, symbol, startTime, endTime, candleCount):
        text = str(symbol or "").strip().upper()
        reference = self.kind == "stock" and (
            text in REFERENCE_NAMES or text in {f"{self.symbolName}-{'I' * n}" for n in (1, 2, 3)}
        )
        key = (symbol, self._currentDay)
        data = self._daily_views.get(key)
        if data is None:
            settled = True
            if reference:
                minute_daily = self._minute_daily(text)
                if minute_daily is None:
                    return None
                data = NPYData(minute_daily)
                settled = self.continuous_resolved(
                    self._continuous_of(text),
                    self._trading_days_since(self._earliest_day(SPOT_HISTORY_DAYS), SPOT_HISTORY_DAYS),
                )
            else:
                frame = self._daily_frame(symbol)
                if frame is None or frame.is_empty():
                    return None
                import polars as pl

                data = NPYData(
                    frame.with_columns(
                        (pl.col("date").cast(pl.Datetime("us")) + pl.duration(hours=15, minutes=30)).alias(
                            "datetime"
                        ),
                        pl.lit(0.0).alias("oi"),
                    ).select(["datetime", "open", "high", "low", "close", "volume", "oi"])
                )
                settled = self.kind != "mcx" or (
                    self._mcx_daily is not None and self._mcx_daily[0] == self._currentDay
                )
            if settled:
                self._daily_views = {
                    **{k: v for k, v in self._daily_views.items() if k[1] == self._currentDay},
                    key: data,
                }
        last = dt.datetime.combine(self._currentDay - dt.timedelta(days=1), dt.time(23, 59, 59, 999999))
        if endTime is None or later_than(endTime, last):
            endTime = last
        if candleCount is not None:
            return data.tail(count=candleCount, end=endTime)
        return data.get(start=startTime, end=endTime)

    def _history_days(
        self, start: dt.datetime | None, count: int | None, limit: int = HISTORY_DAYS
    ) -> list[dt.date]:
        if start is not None:
            days = self._trading_days_since(as_day(start), limit)
        elif count:
            per_day = max(1, len(self._currentminTimestamps) or 375)
            days = self._last_trading_days(math.ceil(count * self.timeframe / per_day), limit)
        else:
            days = []
        return days + [self._currentDay]

    def _continuous_of(self, symbol):
        text = str(symbol or "").strip().upper()
        segment = self.segment if self.segment in FO_SEGMENTS else "NSE_FO"
        if text == self.symbolName and self.kind == "mcx":
            return segment, self._root, 1
        match = CONTINUOUS.fullmatch(text)
        if match is None:
            return None
        root = self._root if match["root"] == self.symbolName else match["root"]
        return segment, root, len(match["rank"])

    def _continuous_days(self, continuous, days) -> str | None:
        if self._history is None or not days:
            return None
        segment, name, rank = continuous
        pseudo = f"~{segment}:{name}-{rank}"
        used = self._earlier_used.get(continuous)
        self._earlier_used[continuous] = (False, max(len(days), used[1] if used else 0))
        if days[0] < self._currentDay - dt.timedelta(days=60):
            floor = self._history_floor.get(pseudo)
            self._history_floor[pseudo] = days[0] if floor is None else min(floor, days[0])
        missing = [d for d in days if (pseudo, d) not in self._bars or not self._bars[(pseudo, d)].complete]
        if missing and pseudo in self.continuous_failed:
            return None
        if missing:
            rows = earlier_days.continuous_range(
                self._history.transport, segment, name, rank, min(missing), max(missing)
            )
            if rows is None:
                self.continuous_failed.add(pseudo)
                return None
            fresh = {d: _CandleSeries() for d in missing}
            for row in rows:
                item = fresh.get(candle_day(int(row[0])))
                if item is not None:
                    item.put(
                        int(row[0]),
                        (float(row[1]), float(row[2]), float(row[3]), float(row[4]), row[5] or 0, row[6]),
                    )
            for d, item in fresh.items():
                item.complete = True
                item.checked = True
                self._bars[(pseudo, d)] = item
        return pseudo

    def continuous_resolved(self, continuous, days) -> bool:
        if continuous is None:
            return True
        segment, name, rank = continuous
        earlier = [self._bars.get((f"~{segment}:{name}-{rank}", d)) for d in days if d != self._currentDay]
        return all(item is not None and item.complete for item in earlier)

    def _frame(self, key, instrument, days, timeframe, continuous=None) -> NPYData | None:
        today = self._currentDay
        if days and days[0] < today - dt.timedelta(days=60):
            floor = self._history_floor.get(key)
            self._history_floor[key] = days[0] if floor is None else min(floor, days[0])
        series = self._candles([key], today)[0]
        option = instrument.instrument_type in ("CE", "PE")
        reach = sum(1 for d in days if d < today)
        if reach and continuous is None:
            used = self._earlier_used.get(key)
            self._earlier_used[key] = (option, max(reach, used[1] if used else 0))
        signature = (key, tuple(days), timeframe, continuous)
        current_greeks = self._greek_rows([key], today)[0] if option else None
        version = (len(series), series.last(), series.revision)
        if current_greeks is not None:
            ready = self._minute_ready[0] if self._minute_ready is not None else None
            missing = ready if ready is not None and ready not in current_greeks else None
            version += (
                len(current_greeks),
                current_greeks.last(),
                current_greeks.revision,
                missing,
                self.pending_minute(),
            )
        cached = self._frames.get(signature)
        if cached is not None and cached[2] and (
            cached[0] == version or self._still_hidden(cached[4], series, current_greeks)
        ):
            self._frames.move_to_end(signature)
            data = cached[1]
            data.update_timestamp(self._currentCandle)
            return data
        split = (
            bool(days)
            and days[-1] == today
            and today not in days[:-1]
            and (timeframe == 1 or self.kind != "delta")
        )
        earlier_days = list(days[:-1]) if split else list(days)
        head = cached[3] if split and cached is not None and cached[2] else None
        if head is None:
            stitched = set()
            pseudo = None
            if continuous is not None:
                pseudo = self._continuous_days(continuous, [d for d in days if d != today])
                if pseudo is not None:
                    stitched = {d for d in days if d != today and self._bars[(pseudo, d)]}
            fetch = [d for d in days if d != today and d not in stitched and not self._cached(key, d, option)]
            if fetch:
                self._earlier([key], fetch)
            head = self._frame_part(
                key, instrument, earlier_days, timeframe, option, current_greeks, stitched, pseudo
            )
            settled = self.continuous_resolved(continuous, days) and all(
                self._cached(key, d, option) for d in days if d != today and d not in stitched
            )
        else:
            settled = True
        tail = (
            self._frame_part(key, instrument, [today], timeframe, option, current_greeks, set(), None)
            if split
            else None
        )
        if head is None and tail is None:
            return None
        if tail is None:
            frame = head
        elif head is None:
            frame = tail
        else:
            frame = {name: np.concatenate([head[name], tail[name]]) for name in head}
        if split and head is not None:
            size = len(head["datetime"])
        data = NPYData(frame)
        if split and head is not None:
            head = {name: values[:size] for name, values in data._columns.items()}
        data._clock = lambda: self._currentCandle
        data.update_timestamp(self._currentCandle)
        hidden = None
        if split and tail is not None and timeframe != 1 and self.kind != "delta":
            hidden = self._hidden_bucket(data, timeframe, series, current_greeks)
        self._frames[signature] = (version, data, settled, head if split else None, hidden)
        self._frames.move_to_end(signature)
        while len(self._frames) > KEPT_FRAMES:
            self._frames.popitem(last=False)
        return data

    def _frame_part(
        self, key, instrument, days, timeframe, option, current_greeks, stitched, pseudo
    ) -> dict[str, np.ndarray] | None:
        columns = {name: [] for name in ("ms", *CANDLE_COLUMNS, *(GREEK_COLUMNS if option else ()))}
        for day in days:
            rows = self._bars[(pseudo, day)] if day in stitched else self._candles([key], day)[0]
            greek_rows = current_greeks if day == self._currentDay else None
            if option and day != self._currentDay:
                greek_rows = self._greek_rows([key], day)[0]
            sessions = self._sessions(day) or self._regular_sessions(day)
            minutes = rows.minutes()
            time_us = ((minutes + IST_OFFSET_MS) % 86_400_000) * 1000
            in_session = np.zeros(len(minutes), dtype=bool)
            for start, end in sessions:
                in_session |= (time_us >= _time_us(start)) & (time_us < _time_us(end))
            stamps = minutes[in_session]
            if not len(stamps):
                continue
            columns["ms"].append(stamps)
            candle_values = rows.columns(in_session, missing_oi=np.nan if self.kind == "delta" else 0.0)
            for name, values in zip(CANDLE_COLUMNS, candle_values, strict=True):
                columns[name].append(values)
            if option:
                presented = {name: [] for name in GREEK_COLUMNS}
                for ms, raw in zip(stamps.tolist(), greek_rows.rows_at(stamps), strict=True):
                    greek = raw
                    if raw is not None or not self._greeks_pending(ms):
                        greek = self._present_greek(instrument.instrument_type, raw)
                    for index, name in enumerate(GREEK_COLUMNS):
                        value = _number(greek[index]) if greek is not None else None
                        presented[name].append(np.nan if value is None else value)
                for name, values in presented.items():
                    columns[name].append(np.asarray(values, dtype=float))
        if not columns["ms"]:
            return None
        stamps = (np.concatenate(columns.pop("ms")) + IST_OFFSET_MS).astype("datetime64[ms]")
        frame = {
            "datetime": stamps.astype("datetime64[us]"),
            **{n: np.concatenate(v) for n, v in columns.items()},
        }
        if option:
            frame["strike"] = np.full(len(stamps), float(instrument.strike), dtype=np.float64)
        scale = self._oi_scale(instrument)
        if scale != 1:
            frame["oi"] = frame["oi"] * scale
        frame = self._present_frame(frame)
        if timeframe != 1:
            frame = self._resample(frame, timeframe, instrument)
        return frame

    def _hidden_bucket(self, data: NPYData, timeframe: int, series, greeks):
        now = self._currentCandle
        if now is None or now.date() != self._currentDay:
            return None
        visible = data._visible_end()
        if visible is None or visible >= len(data._dt):
            return None
        stamp = data._dt[visible].astype("datetime64[us]").item()
        if stamp.date() != self._currentDay:
            return None
        opened = ist_ms(grid.bucket_start(stamp, timeframe, self._origin(stamp.date())))
        return stamp, opened, self._closed_counts(opened, series, greeks)

    def _closed_counts(self, opened: int, series, greeks) -> tuple:
        counts = (int(series.minutes().searchsorted(opened)), series.revision)
        if greeks is not None:
            pending = self.pending_minute()
            counts += (
                int(greeks.minutes().searchsorted(opened)),
                greeks.revision,
                pending if pending is not None and pending < opened else None,
            )
        return counts

    def _still_hidden(self, hidden, series, greeks) -> bool:
        if hidden is None:
            return False
        now = self._currentCandle
        stamp, opened, counts = hidden
        if now is None or now >= stamp or now.date() != self._currentDay:
            return False
        return self._closed_counts(opened, series, greeks) == counts

    def _present_frame(self, frame: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        if self.kind == "delta":
            return frame
        return {
            name: values
            if name == "datetime"
            else _whole_counts(values)
            if name in ("volume", "oi")
            else values.astype(np.float32)
            for name, values in frame.items()
        }

    def _is_cash(self, instrument) -> bool:
        segment = (
            getattr(instrument, "segment", None) or str(getattr(instrument, "key", "") or "").split(":")[0]
        )
        return str(segment) in CASH_SESSION_SEGMENTS

    def _instrument_sessions(self, instrument, day: dt.date) -> list[tuple[dt.time, dt.time]]:
        if self._is_cash(instrument):
            segment = getattr(instrument, "segment", None) or str(instrument.key).split(":")[0]
            return self._cash_sessions(segment, day)
        return self._sessions(day)

    def _note_unfed(self, symbol, key: str, instrument, data) -> None:
        now = self._currentCandle
        if self.kind == "delta" or self._dayPending or key in self._unfed_seen or now is None:
            return
        day = self._currentDay
        if now.date() != day:
            return
        sessions = self._instrument_sessions(instrument, day)
        if not sessions:
            return
        opened = dt.datetime.combine(day, sessions[0][0])
        if now < opened + UNFED_AFTER:
            return
        series = self._bars.get((key, day))
        if series is not None and len(series) and series.minutes()[0] <= ist_ms(now):
            return
        if (key, day) in self._bars_read:
            return
        self._unfed_seen.add(key)
        end = None
        if data is not None and data._live_end:
            end = data._dt[data._live_end - 1].astype("datetime64[us]").item()
        self._unfed.append((str(symbol), key, opened, now, end))

    def take_unfed(self) -> list[tuple]:
        found, self._unfed = self._unfed, []
        return found

    def _series_end(self, instrument):
        cash = instrument is not None and self._is_cash(instrument)
        segment = (
            getattr(instrument, "segment", None) or str(getattr(instrument, "key", "") or "").split(":")[0]
        )

        def end(day):
            sessions = self._cash_sessions(segment, day) if cash else self._sessions(day)
            sessions = sessions or (list(REGULAR_SESSIONS["NSE_EQ"]) if cash else self._regular_sessions(day))
            last = sessions[-1][1]
            return None if last in (dt.time(), dt.time.max) else last

        return end

    def _resample(self, frame: dict[str, np.ndarray], timeframe: int, instrument=None) -> dict[str, np.ndarray]:
        minutes = frame["datetime"]
        out = grid.resample(frame, timeframe, self._origin)
        return grid.stamp_close(out, minutes, timeframe, self._series_end(instrument))

    def getCandleData(self, symbol, startTime=None, endTime=None, timeframe=None, candleCount=None):
        timeframe = self.timeframe if not timeframe else timeframe
        ts = self.getCandlePosition(None)
        if timeframe == "D":
            return self._daily_candles(symbol, startTime, endTime, candleCount)
        if not symbol or ts is None:
            return None
        endTime = ts if not endTime else endTime
        if self._dayPending:
            yesterday = dt.datetime.combine(ts.date() - dt.timedelta(days=1), dt.time.max)
            if not isinstance(endTime, dt.datetime) or endTime > yesterday:
                endTime = yesterday
        found = self._key_of(symbol)
        if found is None:
            return None
        key, instrument = found
        continuous = self._continuous_of(symbol)
        limit = self._history_limit(instrument, continuous)
        start = as_moment(startTime) if candleCount is None else None
        if start is not None and start.date() >= self._currentDay:
            days = [self._currentDay]
        else:
            days = self._history_days(start, candleCount, limit)
        data = self._frame(key, instrument, days, int(timeframe), continuous)
        self._note_unfed(symbol, key, instrument, data)
        if candleCount is not None:
            wanted = int(candleCount)
            exhausted = self._exhausted.get((key, int(timeframe), continuous))
            if exhausted is not None and exhausted <= days[0]:
                days = self._trading_days_since(exhausted, limit) + [self._currentDay]
                data = self._frame(key, instrument, days, int(timeframe), continuous)
                wanted = 0
            earliest = self._earliest_day(limit)
            while wanted > 0 and days[0] > earliest:
                have = len(data.tail(count=wanted, end=endTime)) if data is not None else 0
                if have >= wanted:
                    break
                more = self._last_trading_days(2 * max(1, len(days) - 1), limit)
                if not more or more[0] >= days[0]:
                    break
                days = more + [self._currentDay]
                widened = self._frame(key, instrument, days, int(timeframe), continuous)
                if widened is None or (data is not None and len(widened._dt) == len(data._dt)):
                    data = widened if widened is not None else data
                    if self.continuous_resolved(continuous, days):
                        self._exhausted[(key, int(timeframe), continuous)] = days[0]
                    break
                data = widened
        if data is None or data.is_empty():
            return None
        if candleCount is not None:
            return data.tail(count=candleCount, end=endTime)
        if not startTime:
            startTime = (
                self.get_day_start_datetime(ts.date())
                if self.kind == "mcx"
                else dt.datetime.combine(ts.date(), self._session_start_time(ts.date()))
            )
        return data.get(start=startTime, end=endTime)


def _price(value) -> float | None:
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else number


def _whole(value) -> int:
    if value is None:
        return 0
    number = math.trunc(float(value)) if math.isfinite(float(value)) else -1
    return number if 0 <= number < UINT64_LIMIT else 0


def _merged(rows: list[tuple]) -> tuple:
    opens, highs, lows, closes = (
        [price for price in (_price(row[index]) for row in rows) if price is not None] for index in range(4)
    )
    return (
        opens[0] if opens else None,
        max(highs) if highs else None,
        min(lows) if lows else None,
        closes[-1] if closes else None,
        sum(_whole(row[4]) for row in rows),
        rows[-1][5],
    )


def _gap_spans(bars, series, before: int) -> list[tuple[int, int]]:
    minutes = bars.minutes()
    minutes = minutes[: int(minutes.searchsorted(before))]
    known = series.minutes()
    if not len(minutes) or not len(known):
        return []
    at = np.minimum(known.searchsorted(minutes), len(known) - 1)
    absent = np.flatnonzero(known[at] != minutes)
    if not len(absent):
        return []
    edges = np.flatnonzero(np.diff(absent) > 1)
    firsts = minutes[absent[np.r_[0, edges + 1]]].tolist()
    lasts = minutes[absent[np.r_[edges, len(absent) - 1]]].tolist()
    if len(firsts) > GAP_SPANS:
        firsts, lasts = firsts[:GAP_SPANS], [*lasts[: GAP_SPANS - 1], lasts[-1]]
    return list(zip(firsts, lasts, strict=True))


def _whole_counts(values: np.ndarray) -> np.ndarray:
    whole = np.trunc(np.asarray(values, dtype=np.float64))
    kept = np.isfinite(whole) & (whole >= 0) & (whole < UINT64_LIMIT)
    out = np.zeros(whole.shape, dtype=np.uint64)
    out[kept] = whole[kept].astype(np.uint64)
    return out


def _time_us(time: dt.time) -> int:
    return ((time.hour * 60 + time.minute) * 60 + time.second) * 1_000_000 + time.microsecond


def _has_trade(candle) -> bool:
    if candle.volume > 0 or candle.backfilled:
        return True
    segment = candle.key.partition(":")[0]
    return segment.endswith("_INDEX") or segment.startswith("DELTA")


def _candle_row(candle) -> tuple:
    return (
        candle.open / 100,
        candle.high / 100,
        candle.low / 100,
        candle.close / 100,
        candle.volume or 0,
        candle.oi,
    )


def _greek_row(row) -> tuple:
    return (row.iv, row.delta, row.gamma, row.theta, row.vega)
