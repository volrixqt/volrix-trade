from __future__ import annotations

import bisect
import datetime as dt
import json
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from core.catalog import delta_products
from core.marketdata.codec import decode_candles
from core.marketdata.store import bar_key, straddle_key
from core.streams.delta import INDEXES, in_scope, index_key
from strategy.sdk.delta.delta_contracts import (
    DAILY_SETTLEMENT,
    EXPIRY_ORDER,
    EXPIRY_TYPES,
    LOT_SIZE,
    SEGMENT,
    asset_name,
    daily_cycle_expiry,
    display_symbol,
    expiry_exit_candle,
    ist_naive,
    matches,
    option_symbol,
    parse_symbol,
    previous_standard_expiry,
    select_expiries,
    strike_text,
    try_parse,
)
from strategy.sdk.market import candles as grid
from strategy.sdk.market.data import (
    MINUTE,
    SPOT_HISTORY_DAYS,
    DataFetch,
    LiveData,
    _number,
    as_day,
    as_moment,
    ist_ms,
    naive_ist,
)
from strategy.sdk.market.expiries import LOOKBACK_DAYS
from strategy.sdk.market.npdata import NPYData
from strategy.sdk.market.npdata import later_than as end_later
from strategy.sdk.market.series import _Series

FIRST_SEEN = dt.datetime.min
DELTA_HISTORY_START = dt.date(2024, 1, 1)
DERIVED = ("ATM", "SYN")
INDEX_NAMES = {symbol: name for name, (_, symbol) in INDEXES.items()}
PRICE_FIELDS = ("open", "high", "low", "close")
POINT_FIELDS = (
    "open",
    "high",
    "low",
    "close",
    "oi",
    "volume",
    "gamma",
    "theta",
    "iv",
    "vega",
    "delta",
    "strike",
)
GREEK_NAMES = ("iv", "delta", "gamma", "theta", "vega")
GREEK_PLACES = (4, 4, 6, 2, 2)
ATM_FIELDS = (*PRICE_FIELDS, "volume", "oi", "iv")
STRADDLE_FIELDS = (*ATM_FIELDS, "strike")
LISTED_TYPES = {
    "daily": ("daily", "weekly", "monthly"),
    "weekly": ("weekly", "monthly"),
    "monthly": ("monthly",),
}


@dataclass(frozen=True)
class DeltaRecord:
    key: str | None
    symbol: str
    instrument_type: str
    lot_size: float | None
    tick_size: float | None
    strike: float | None
    expiry: dt.date | None
    expiry_at: dt.datetime | None
    display_name: str
    product: Any = None
    segment: str = SEGMENT

    @property
    def derived(self) -> bool:
        return self.instrument_type in DERIVED

    @property
    def name(self) -> str:
        return self.symbol


@dataclass
class _Index:
    perpetual: Any
    options: dict
    by_expiry: dict
    by_key: dict
    listings: dict


def listed_matches(expiry: dt.datetime, expiry_type: str, kind: str) -> bool:
    if kind == "all":
        return True
    standard = expiry.time() == DAILY_SETTLEMENT
    if kind == "special":
        return not standard
    if not standard:
        return False
    if expiry_type in LISTED_TYPES["daily"]:
        return expiry_type in LISTED_TYPES[kind]
    return matches(expiry, kind)


def settlement(product) -> dt.datetime | None:
    if product is None or product.settlement_time is None:
        return None
    return ist_naive(product.settlement_time)


class DeltaFetch(DataFetch):
    def _format_strike_component(self, strike):
        return strike_text(strike)

    def _expiry_prefix(self, expiry):
        return ist_naive(expiry).strftime("%Y%m%dT%H%M%S%f")

    def daily_expiry(self, timestamp, offset=0, observed_until=None):
        expiry = daily_cycle_expiry(timestamp, offset)
        first_seen = self._data.listings().get(expiry)
        observed_until = timestamp if observed_until is None else observed_until
        if first_seen is not None and first_seen <= observed_until and timestamp < expiry:
            return expiry
        return None

    def sorted_exp(self, date, observed_until=None):
        timestamp = date if isinstance(date, dt.datetime) else dt.datetime.combine(date, dt.time())
        listings = self._data.listings()
        return {kind: select_expiries(listings, timestamp, kind, observed_until) for kind in EXPIRY_ORDER}

    def get_exps(self, date):
        return self.sorted_exp(date)

    def previous_expiry(self, timestamp, kind):
        if kind not in EXPIRY_TYPES:
            raise ValueError("Unsupported Delta expiry type")
        known = [e for e in self._data.known_expiries() if e <= timestamp and matches(e, kind)]
        found = known[-1] if known else None
        listed = self._data.calendar_expiries(timestamp)
        if listed:
            settled = [
                at for at, expiry_type in listed if at <= timestamp and listed_matches(at, expiry_type, kind)
            ]
            if settled:
                return max(settled[-1], found) if found is not None else settled[-1]
        else:
            self._data._calendar_fallback(
                timestamp.date(), "Delta's product lists and the daily 17:30 settlement rule"
            )
        if kind != "special":
            rule = previous_standard_expiry(timestamp, "daily" if kind == "all" else kind)
            if rule is not None and (found is None or rule > found):
                found = rule
        return found

    def get_prev_exps(self, date):
        stamp = date if isinstance(date, dt.datetime) else dt.datetime.combine(date, dt.time())
        return {kind: self.previous_expiry(stamp, kind) for kind in EXPIRY_ORDER}

    def fetchTimeStamp(self, timestamp, symbol, timeframe=1, as_dict=True):
        if timestamp is None:
            return {}
        data = self._data
        symbol = data.underlyingName if symbol in (None, data.symbolName) else symbol
        quotes = data.exact_quotes([symbol], as_moment(timestamp))
        quote = quotes.get(symbol)
        if not quote:
            return {}
        return {**quote, "datetime": as_moment(timestamp)}

    def fetchTimeStampALL(self, timestamp, symbol=None, exp=None, timeframe=1, as_dict=True):
        if symbol:
            quote = self.fetchTimeStamp(timestamp, symbol, timeframe, as_dict)
            return {symbol: quote} if quote else {}
        if timestamp is None:
            return {}
        data = self._data
        names = data.option_symbols(ist_naive(exp)) if exp is not None else data._universe()
        return data.exact_quotes(names, as_moment(timestamp))

    def fetchMultiData(self, timestamp, symbols=None, columns=None, exp=None):
        result = self.fetchTimeStampALL(timestamp, exp=exp)
        if symbols:
            result = {s: result[s] for s in symbols if s in result}
        if columns:
            return {s: {c: q.get(c) for c in columns} for s, q in result.items()}
        return result

    def _candidates(self, timestamp, expiry, side):
        if expiry is None or timestamp is None or timestamp >= expiry:
            return []
        data = self._data
        names = data.option_symbols(expiry, side)
        quotes = data.exact_quotes(names, timestamp)
        return [(s, parse_symbol(s)[2], quotes[s]) for s in names if s in quotes]

    def strikewithmoneyness(self, ltp, side, exp, moneyness="atm", timestamp=None):
        timestamp = as_moment(timestamp) or self._data._currentCandle
        expiry = ist_naive(exp) if isinstance(exp, dt.datetime) else exp
        strikes = sorted(strike for _, strike, _ in self._candidates(timestamp, expiry, side))
        if not strikes or ltp is None or not np.isfinite(ltp):
            return None
        index = min(range(len(strikes)), key=lambda i: abs(strikes[i] - ltp))
        if isinstance(moneyness, (int, np.integer)) and not isinstance(moneyness, bool):
            moneyness = "atm" if moneyness == 0 else f"{'itm' if moneyness > 0 else 'otm'}{abs(moneyness)}"
        if moneyness != "atm":
            if (
                not isinstance(moneyness, str)
                or moneyness[:3] not in {"itm", "otm"}
                or not moneyness[3:].isdigit()
            ):
                raise ValueError("Invalid moneyness")
            up = (moneyness[:3] == "otm" and side == "CE") or (moneyness[:3] == "itm" and side == "PE")
            index += int(moneyness[3:]) * (1 if up else -1)
        return strikes[index] if 0 <= index < len(strikes) else None

    def _symbolwithPremium(self, timestamp, expiry, premium, side, approximate="near", by="close"):
        timestamp = as_moment(timestamp) or self._data._currentCandle
        values = [
            (s, k, abs(q[by]))
            for s, k, q in self._candidates(timestamp, expiry, side)
            if q.get(by) is not None and np.isfinite(q[by])
        ]
        target = abs(premium)
        if approximate == ">":
            values = [r for r in values if r[2] > target]
        elif approximate == "<":
            values = [r for r in values if r[2] < target]
        elif approximate != "near":
            raise ValueError("Invalid premium comparison")
        return min(values, key=lambda r: (abs(r[2] - target), r[1]))[0] if values else None

    def synthetic_futures_price(self, exp, timestamp, field="close"):
        if field not in {"open", "close"}:
            raise ValueError("Delta synthetic futures have open and close prices only")
        if not exp or timestamp is None:
            return None
        return self._data.synthetic_price(ist_naive(exp), as_moment(timestamp), field)


class DeltaData(LiveData):
    fetch_class = DeltaFetch
    _metrics_expiry_types = EXPIRY_TYPES
    _metrics_expiry_key = staticmethod(ist_naive)

    def _setup(self, name: str, segment: str | None) -> None:
        asset = asset_name(name)
        wanted = (segment or "").strip().upper() or None
        if wanted not in (None, SEGMENT):
            raise ValueError(f"{name} trades on Delta Exchange (segment DELTA_FO), not {wanted}.")
        source = self._catalog_source
        if isinstance(source, (delta_products.DeltaProducts, delta_products.ProductsCache)):
            self._product_source = source
        else:
            self._product_source = delta_products.ProductsCache(self.data_dir)
        self._index_cache = (None, None)
        self._straddles: dict[tuple, _Series] = {}
        self._previous_known: list[dt.datetime] | None = None
        self._listed_expiries: tuple[dt.date, list[tuple[dt.datetime, str]]] | None = None
        self._option_history = None
        self.symbolName = asset
        self.underlyingName = asset + "USD"
        self._root = asset
        self.segment = SEGMENT
        self.kind = "delta"
        self.calendar_segment = SEGMENT
        self._spot_key = index_key(asset)
        index = self._index()
        perpetual = index.perpetual
        self._lot_size = float(perpetual.contract_value) if perpetual and perpetual.contract_value else None
        if self._lot_size is None:
            self._lot_size = LOT_SIZE[asset]

    def _products(self):
        source = self._product_source
        products = source.current() if isinstance(source, delta_products.ProductsCache) else source
        if products is None:
            raise LookupError(
                "Delta's product list hasn't been downloaded yet (DATA_DIR/delta/products.json). "
                "Update instruments first."
            )
        return products

    def _index(self) -> _Index:
        products = self._products()
        if self._index_cache[0] is products:
            return self._index_cache[1]
        asset = self.symbolName
        scoped = [p for p in products.products.values() if in_scope(p, asset)]
        perpetuals = [p for p in scoped if p.perpetual]
        perpetual = min(perpetuals, key=lambda p: p.product_id) if perpetuals else None
        options, by_expiry, by_key = {}, {}, {}
        for product in scoped:
            by_key[product.key] = product
            if product.instrument_type not in ("CE", "PE") or product.strike is None:
                continue
            expiry = settlement(product)
            if expiry is None:
                continue
            strike = float(product.strike)
            options[(expiry, product.instrument_type, strike)] = product
            by_expiry.setdefault(expiry, []).append((strike, product.instrument_type, product))
        for rows in by_expiry.values():
            rows.sort(key=lambda row: (row[0], row[1]))
        index = _Index(perpetual, options, by_expiry, by_key, dict.fromkeys(sorted(by_expiry), FIRST_SEEN))
        self._index_cache = (products, index)
        return index

    def listings(self) -> dict:
        index = self._index()
        if self._redis is None:
            return index.listings
        day = self._currentDay
        state = getattr(self, "_first_quotes", None)
        if state is None or state[0] != day or state[3] is not index:
            state = self._first_quotes = [day, {}, None, index]
        seen = state[1]
        current = self._currentCandle
        if state[2] != current:
            state[2] = current
            start = dt.datetime.combine(day, dt.time())
            wanted = [
                (expiry, product.key)
                for expiry, rows in index.by_expiry.items()
                if expiry not in seen and expiry > start
                for _, _, product in rows
            ]
            cached, asked = [], []
            for expiry, key in wanted:
                series = self._bars.get((key, day))
                (cached if series is not None and len(series) else asked).append((expiry, key, series))

            def fetch(redis):
                pipe = redis.pipeline(transaction=False)
                for _, key, _ in asked:
                    pipe.zrange(bar_key(day, key), 0, 0)
                return pipe.execute()

            found = self._redis_call(fetch) if asked else []
            firsts = [(expiry, int(series.minutes()[0])) for expiry, _, series in cached]
            for (expiry, _, _), payloads in zip(asked, found or [], strict=False):
                for payload in payloads or ():
                    for record in decode_candles(payload):
                        firsts.append((expiry, record.minute))
            for expiry, minute in firsts:
                moment = naive_ist(minute)
                if moment.date() == day and (expiry not in seen or moment < seen[expiry]):
                    seen[expiry] = moment
        return {expiry: seen[expiry] for expiry in sorted(seen)}

    def known_expiries(self) -> list[dt.datetime]:
        if self._previous_known is None:
            found = set()
            previous = delta_products.read(
                delta_products.products_root(self.data_dir) / delta_products.PREVIOUS_FILE
            )
            if previous is not None:
                for product in previous.products.values():
                    if in_scope(product, self.symbolName) and product.instrument_type in ("CE", "PE"):
                        moment = settlement(product)
                        if moment is not None:
                            found.add(moment)
            self._previous_known = sorted(found)
        return sorted(set(self._previous_known) | set(self._index().by_expiry))

    def calendar_expiries(self, timestamp: dt.datetime) -> list[tuple[dt.datetime, str]] | None:
        day = timestamp.date()
        if self._listed_expiries is not None and self._listed_expiries[0] == day:
            return self._listed_expiries[1]
        source = getattr(self, "_expiry_source", None)
        if source is None:
            return None
        start = day - dt.timedelta(days=LOOKBACK_DAYS)
        found = source.listed("DELTA", self.symbolName, start, day + dt.timedelta(days=1), "OPTIONS")
        if found is None:
            return None
        listed = sorted(
            (e.at, e.expiry_type)
            for e in found
            if e.at is not None and "OPTIONS" in e.contract_types and e.status != "cancelled"
        )
        self._listed_expiries = (day, listed)
        return listed

    @property
    def underlying_key(self) -> str | None:
        return self._spot_key

    def _clock(self) -> dt.datetime:
        return self._currentCandle + MINUTE

    def _origin(self, day: dt.date) -> dt.time:
        return grid.DELTA_ORIGIN

    def _bucket(self, moment: dt.datetime) -> dt.datetime:
        return grid.bucket_start(moment, self.timeframe, grid.DELTA_ORIGIN, wraps=True)

    def _day_starts(self, day: dt.date, minutes: list[dt.datetime]) -> list[dt.datetime]:
        return [m for m in minutes if grid.delta_starts(m, self.timeframe)]

    def _close_stamps(self, day: dt.date) -> list[dt.datetime]:
        return [m for m in self._session_minutes(day) if grid.delta_stamp(m, self.timeframe)]

    def closes_candle(self, moment) -> bool:
        return grid.delta_closes(as_moment(moment), self.timeframe)

    def _present_frame(self, frame: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        rounding = {
            "open": 4,
            "high": 4,
            "low": 4,
            "close": 4,
            "oi": 8,
            **dict(zip(GREEK_NAMES, GREEK_PLACES, strict=True)),
        }
        return {
            name: np.round(values, rounding[name]) if name in rounding else values for name, values in frame.items()
        }

    def _resample(self, frame: dict[str, np.ndarray], timeframe: int, instrument=None) -> dict[str, np.ndarray]:
        minutes = frame["datetime"]
        out = grid.resample(frame, timeframe, self._origin, wraps=True, complete=True)
        return grid.stamp_close(out, minutes, timeframe, lambda day: None, grid.DELTA_ORIGIN)

    def _oi_scale(self, instrument) -> float:
        size = getattr(instrument, "lot_size", None)
        if size and getattr(instrument, "instrument_type", None) in ("CE", "PE", "FUT"):
            return float(size)
        return 1

    def _record(self, product) -> DeltaRecord:
        size = float(product.contract_value) if product.contract_value else LOT_SIZE.get(product.underlying)
        expiry = settlement(product)
        if product.perpetual:
            symbol = product.underlying + "USD"
        elif product.instrument_type in ("CE", "PE"):
            symbol = option_symbol(product.underlying, expiry, product.strike, product.instrument_type)
        else:
            symbol = product.symbol
        try:
            display = display_symbol(symbol)
        except ValueError:
            display = product.display_name
        return DeltaRecord(
            key=product.key,
            symbol=symbol,
            instrument_type=product.instrument_type,
            lot_size=size,
            tick_size=float(product.tick_size) if product.tick_size is not None else None,
            strike=float(product.strike) if product.strike is not None else None,
            expiry=product.expiry,
            expiry_at=expiry,
            display_name=display,
            product=product,
        )

    def _index_record(self, asset: str) -> DeltaRecord:
        token, name = INDEXES[asset]
        return DeltaRecord(
            key=index_key(asset),
            symbol=name,
            instrument_type="INDEX",
            lot_size=None,
            tick_size=None,
            strike=None,
            expiry=None,
            expiry_at=None,
            display_name=f"{asset} index ({name})",
            segment="DELTA_INDEX",
        )

    def _derived_record(self, symbol: str, expiry: dt.datetime, side: str) -> DeltaRecord:
        return DeltaRecord(
            key=None,
            symbol=symbol,
            instrument_type=side,
            lot_size=None,
            tick_size=None,
            strike=None,
            expiry=expiry.date(),
            expiry_at=expiry,
            display_name=display_symbol(symbol),
        )

    def resolve(self, symbol):
        text = str(symbol or "").strip().upper()
        if not text:
            raise LookupError("Give a symbol to look up.")
        found = self._resolved.get(text)
        if found is not None:
            return found
        found = self._lookup(text)
        if found is None:
            raise LookupError(
                f"{symbol} isn't a listed Delta Exchange contract on {self._currentDay.isoformat()}."
            )
        self._resolved[text] = found
        if found.key is not None:
            self._keys.setdefault(found.key, found.symbol)
        return found

    def _lookup(self, text: str):
        index = self._index()
        if text.startswith("DELTA_INDEX:"):
            for asset in INDEXES:
                if index_key(asset) == text and asset == self.symbolName:
                    return self._index_record(asset)
            return None
        if ":" in text:
            product = index.by_key.get(text)
            return self._record(product) if product is not None else None
        if text in INDEX_NAMES:
            return self._index_record(INDEX_NAMES[text]) if INDEX_NAMES[text] == self.symbolName else None
        parsed = try_parse(text)
        if parsed is None:
            return None
        asset, expiry, strike, side = parsed
        if asset != self.symbolName:
            return None
        if side == "PERP":
            return self._record(index.perpetual) if index.perpetual is not None else None
        if side in DERIVED:
            return self._derived_record(text, expiry, side)
        product = index.options.get((expiry, side, strike))
        return self._record(product) if product is not None else None

    def symbol_for(self, key: str) -> str | None:
        key = str(key or "").strip().upper()
        if key in self._keys:
            return self._keys[key]
        if key == self._spot_key:
            return INDEXES[self.symbolName][1]
        product = self._index().by_key.get(key)
        if product is None:
            return None
        text = self._record(product).symbol
        self._keys[key] = text
        return text

    def contract_symbol(self, symbol: str) -> str:
        parsed = try_parse(symbol)
        if parsed is not None and parsed[3] == "PERP":
            return parsed[0]
        return symbol

    def strategy_symbol(self, symbol):
        parsed = try_parse(symbol) if symbol else None
        if parsed is not None and parsed[3] == "PERP":
            return parsed[0] + "USD"
        return symbol

    def option_symbols(self, expiry, side=None) -> list[str]:
        if expiry is None:
            return []
        rows = self._index().by_expiry.get(ist_naive(expiry), [])
        return [
            option_symbol(self.symbolName, ist_naive(expiry), strike, kind)
            for strike, kind, _ in rows
            if side is None or kind == side
        ]

    def option_strikes(self, expiry) -> list[float]:
        rows = self._index().by_expiry.get(ist_naive(expiry), []) if isinstance(expiry, dt.datetime) else []
        return sorted({strike for strike, _, _ in rows})

    def set_strikeDiff(self, date=None):
        self.strikeDiff = None

    def load_day(self, date=None):
        day = as_day(date) if date else self._currentDay
        if day != self._currentDay:
            self.set_day(day)

    def set_day(self, day) -> None:
        if as_day(day) != self._currentDay:
            self._straddles = {
                entry: series
                for entry, series in self._straddles.items()
                if as_day(day) - dt.timedelta(days=3) <= entry[1] <= as_day(day)
            }
        super().set_day(day)

    def getTimeStamp(self, idx):
        current = self._currentCandle
        if idx == -1:
            return current
        stamps = self._allTimeStamps
        count = bisect.bisect_right(stamps, current)
        through = list(stamps[:count])
        if not (count and stamps[count - 1] == current):
            through.append(current)
        if idx < 0:
            through = self._earlier_stamps(through, -idx)
        position = idx if idx >= 0 else len(through) + idx
        if not 0 <= position < len(through):
            return None
        return through[position]

    def _select_expiry(self, expType="daily", expNo=None, timestamp=None):
        if expType not in EXPIRY_TYPES:
            raise ValueError(f"Unsupported Delta expiry type: {expType}")
        rank = 0 if expNo is None else expNo
        if isinstance(rank, bool) or not isinstance(rank, (int, np.integer)) or rank < 0:
            raise ValueError("expNo must be a non-negative integer")
        rank = int(rank)
        timestamp = ist_naive(timestamp) if timestamp is not None else self._clock()
        known_until = min(timestamp, self._currentCandle)
        if expType == "daily":
            return self.dataFetch.daily_expiry(timestamp, rank, known_until)
        expiries = self.dataFetch.sorted_exp(timestamp, known_until)[expType]
        return expiries[rank] if rank < len(expiries) else None

    def set_expiries(self, date=None):
        day = as_day(date) if date else self._currentDay
        if day != self._currentDay:
            self.set_day(day)
        self._sortedExp = self.dataFetch.sorted_exp(self._currentCandle)
        self._expiries = self._sortedExp
        self._prev_expiries = self.dataFetch.get_prev_exps(self._clock())

    def getExpiry(self, expType="daily", expNo=None):
        return self._select_expiry(expType, expNo)

    def getPrevExpiry(self, expType="daily"):
        if expType not in EXPIRY_TYPES:
            raise ValueError("Unsupported Delta expiry type")
        return self.dataFetch.previous_expiry(self._clock(), expType)

    def calculateDTE(self, expType="daily", expNo=0):
        expiry = self.getExpiry(expType, expNo)
        return (expiry.date() - self._clock().date()).days if expiry else None

    def calculateDFE(self, expType="daily"):
        expiry = self.getPrevExpiry(expType)
        return (self._clock().date() - expiry.date()).days if expiry else None

    def nearest_dte(self, day) -> int | None:
        stamp = dt.datetime.combine(as_day(day), dt.time())
        expiries = self.dataFetch.sorted_exp(stamp)["all"]
        return (expiries[0].date() - stamp.date()).days if expiries else None

    def future_expiry(self, expNo=0):
        raise ValueError("Delta has a single perpetual, without expiry ranks")

    def getFutSymbol(self, expNo=0):
        if expNo not in (0, None):
            raise ValueError("Delta has a single perpetual, without expiry ranks")
        return self.underlyingName

    def getFutSymbolKey(self, expNo=0):
        return self.getFutSymbol(expNo)

    def getLotSize(self):
        perpetual = self._index().perpetual
        if perpetual is not None and perpetual.contract_value:
            return float(perpetual.contract_value)
        return self._lot_size

    def getMultiplier(self):
        return self.getLotSize()

    def contract_lot_size(self, symbol):
        try:
            return self.resolve(symbol).lot_size
        except LookupError:
            return None

    def _getExpiryFromSymbol(self, symbol):
        parsed = try_parse(symbol) if symbol else None
        return parsed[1] if parsed else None

    def expiry_cutoff(self, expiry_day) -> dt.datetime | None:
        if expiry_day is None:
            return None
        if isinstance(expiry_day, dt.datetime):
            return expiry_exit_candle(ist_naive(expiry_day))
        return expiry_exit_candle(dt.datetime.combine(as_day(expiry_day), DAILY_SETTLEMENT))

    def _straddle_rows(self, expiry: dt.datetime, day: dt.date) -> _Series | None:
        if self._redis is None:
            return None
        same_date = [e for e in self.listings() if e.date() == expiry.date()]
        if len(same_date) > 1:
            return None
        entry = (expiry.date(), day)
        series = self._straddles.get(entry)
        today = day == self._currentDay
        current = self._currentCandle
        checked = (current, self._minute_ready) if today else True
        pending = None
        if today and current is not None:
            minute = ist_ms(current)
            if self._greeks_pending(minute):
                pending = minute
        name = straddle_key(day, SEGMENT, self.symbolName, expiry.date())
        if series is None:
            series = self._straddles[entry] = _Series(len(STRADDLE_FIELDS) + len(PRICE_FIELDS))
            rows = self._redis_call(lambda redis: redis.zrange(name, 0, -1))
        elif today and series.checked != checked:
            start = self._tail_start(series, pending)
            rows = self._redis_call(lambda redis: redis.zrangebyscore(name, start, "+inf"))
        else:
            rows = None
        if not series and rows:
            series.reserve(len(rows))
        for payload in rows or ():
            try:
                row = json.loads(payload)
                series.put(int(row["minute"]), _straddle_values(row))
            except (ValueError, KeyError, TypeError):
                continue
        if rows is not None:
            series.checked = checked
        if pending is not None and pending not in series:
            series.checked = False
        return series

    def _straddle_at(self, expiry: dt.datetime, moment: dt.datetime, exact: bool):
        series = self._straddle_rows(expiry, moment.date())
        if series is None:
            return None
        target = ist_ms(moment)
        if exact or self._greeks_pending(target) or target in series:
            return series.row_at(target, exact=True)
        return series.row_at(target, exact=False)

    def synthetic_price(self, expiry: dt.datetime, moment: dt.datetime, field: str = "close"):
        row = self._straddle_at(expiry, moment, exact=True)
        if row is not None:
            value = (
                _number(row[len(STRADDLE_FIELDS) + PRICE_FIELDS.index(field)])
                if field in PRICE_FIELDS
                else None
            )
            if value is not None:
                return value
        return self._computed_synthetic(expiry, moment, field)

    def _computed_synthetic(self, expiry: dt.datetime, moment: dt.datetime, field: str):
        if moment >= expiry:
            return None
        index_series = self._candles([self._spot_key], moment.date())[0]
        target = ist_ms(moment)
        index_row = index_series.row_at(target, exact=False)
        if index_row is None:
            return None
        forward = index_row[3]
        names = self.option_symbols(expiry)
        quotes = self.exact_quotes(names, moment)
        pairs: dict[float, dict[str, float]] = {}
        for name, quote in quotes.items():
            _, _, strike, side = parse_symbol(name)
            pairs.setdefault(strike, {})[side] = quote
        candidates = sorted(strike for strike, sides in pairs.items() if "CE" in sides and "PE" in sides)
        if not candidates or forward is None:
            return None
        strike = min(candidates, key=lambda value: (abs(value - forward), value))
        return strike + pairs[strike]["CE"][field] - pairs[strike]["PE"][field]

    def exact_quotes(self, names, moment) -> dict[str, dict]:
        if moment is None:
            return {}
        records = {}
        for name in names:
            try:
                record = self.resolve(name)
            except LookupError:
                continue
            records[name] = record
        day = moment.date()
        target = ist_ms(moment)
        plain = {name: record for name, record in records.items() if not record.derived}
        keys = list(dict.fromkeys(record.key for record in plain.values()))
        series = dict(zip(keys, self._candles(keys, day), strict=True))
        option_keys = {record.key for record in plain.values() if record.instrument_type in ("CE", "PE")}
        options = [key for key in keys if key in option_keys]
        greeks = dict(zip(options, self._greek_rows(options, day), strict=True))
        out = {}
        for name, record in plain.items():
            row = series[record.key].row_at(target)
            if row is None:
                continue
            greek = greeks[record.key].row_at(target) if record.key in greeks else None
            payload = self._payload(record, row, greek, moment)
            payload.pop("datetime", None)
            out[name] = payload
        for name, record in records.items():
            if record.derived:
                payload = self._derived_payload(record, moment, exact=True)
                if payload is not None:
                    payload.pop("datetime", None)
                    out[name] = payload
        return out

    def _derived_payload(self, record: DeltaRecord, moment: dt.datetime, exact: bool = False):
        row = self._straddle_at(record.expiry_at, moment, exact)
        if row is None:
            return None
        if record.instrument_type == "SYN":
            values = dict(zip(PRICE_FIELDS, map(_number, row[len(STRADDLE_FIELDS) :]), strict=True))
            if values["close"] is None:
                return None
            return {**values, "volume": None, "oi": None, "datetime": moment}
        out = dict(zip(ATM_FIELDS, map(_number, row[: len(ATM_FIELDS)]), strict=True))
        if out["close"] is None:
            return None
        out.update(
            delta=None,
            gamma=None,
            theta=None,
            vega=None,
            strike=_number(row[len(ATM_FIELDS)]),
            datetime=moment,
        )
        return out

    def _payload(self, instrument, row, greek, moment, *, pending: bool = False) -> dict:
        open_, high, low, close, volume, oi = row
        out = dict.fromkeys(POINT_FIELDS)
        for name, value in zip(PRICE_FIELDS, (open_, high, low, close), strict=True):
            number = _number(value)
            out[name] = round(number, 4) if number is not None else None
        number = _number(oi) if oi is not None else None
        out["oi"] = round(number * self._oi_scale(instrument), 8) if number is not None else None
        out["volume"] = _number(volume) if volume is not None else None
        if instrument.instrument_type in ("CE", "PE"):
            values = [_number(v) for v in greek] if greek is not None else [None] * 5
            for name, value, places in zip(GREEK_NAMES, values, GREEK_PLACES, strict=True):
                out[name] = round(value, places) if value is not None else None
            out["strike"] = float(instrument.strike) if instrument.strike is not None else None
        out["datetime"] = moment
        return out

    def _carried(self, record, series, target: int, moment: dt.datetime):
        expiry = record.expiry_at
        if expiry is not None and moment.replace(second=0, microsecond=0) >= expiry:
            return None
        index = series._index(target - 60_000, exact=False)
        while index >= 0:
            close = _number(series._row(index)[3])
            if close is not None and close > 0:
                row = (close, close, close, close, 0, None)
                return self._payload(record, row, None, moment)
            index -= 1
        return None

    def _window_rows(self, record, end: dt.datetime, timeframe: int):
        rows = []
        first = end - dt.timedelta(minutes=timeframe - 1)
        for day in sorted({first.date(), end.date()}):
            series = self._candles([record.key], day)[0]
            lo = max(ist_ms(first), ist_ms(dt.datetime.combine(day, dt.time())))
            rows.extend(
                series.between(lo, min(ist_ms(end), ist_ms(dt.datetime.combine(day, dt.time(23, 59)))))
            )
        expected = [ist_ms(first) + 60_000 * n for n in range(timeframe)]
        if [ms for ms, _ in rows] != expected:
            return None
        return rows

    def _plain_point(self, record, moment: dt.datetime, timeframe: int):
        minute = moment.replace(second=0, microsecond=0)
        target = ist_ms(minute)
        option = record.instrument_type in ("CE", "PE")
        if timeframe <= 1:
            series = self._candles([record.key], minute.date())[0]
            row = series.row_at(target)
            if row is None:
                return (
                    self._carried(record, series, target, moment)
                    if option or record.instrument_type == "FUT"
                    else None
                )
            greek = self._greek_at(record.key, minute.date(), target) if option else None
            return self._payload(record, row, greek, moment)
        rows = self._window_rows(record, minute, timeframe)
        if rows is None:
            return None
        values = [row for _, row in rows]
        if any(_number(v) is None for row in values for v in row[:4]):
            return None
        volumes = [_number(row[4]) if row[4] is not None else None for row in values]
        last = values[-1]
        merged = (
            values[0][0],
            max(row[1] for row in values),
            min(row[2] for row in values),
            last[3],
            None if any(v is None for v in volumes) else sum(volumes),
            last[5],
        )
        greek = self._greek_at(record.key, minute.date(), target) if option else None
        return self._payload(record, merged, greek, moment)

    def _derived_point(self, record, moment: dt.datetime, timeframe: int):
        minute = moment.replace(second=0, microsecond=0)
        if timeframe <= 1:
            payload = self._derived_payload(record, minute, exact=True)
            if payload is not None:
                payload["datetime"] = moment
            return payload
        quotes = []
        for n in range(timeframe - 1, -1, -1):
            quote = self._derived_payload(record, minute - dt.timedelta(minutes=n), exact=True)
            if quote is None or any(quote.get(name) is None for name in PRICE_FIELDS):
                return None
            quotes.append(quote)
        out = dict(quotes[-1])
        out.update(
            open=quotes[0]["open"],
            high=max(q["high"] for q in quotes),
            low=min(q["low"] for q in quotes),
            datetime=moment,
        )
        if record.instrument_type == "ATM":
            volumes = [q.get("volume") for q in quotes]
            out["volume"] = None if any(v is None for v in volumes) else sum(volumes)
        return out

    def _point(self, symbol, moment: dt.datetime, timeframe: int):
        try:
            record = self.resolve(symbol)
        except LookupError:
            return None
        minute = moment.replace(second=0, microsecond=0)
        current = self._currentCandle
        if current is not None and minute > current:
            return None
        if current is not None and minute.date() != current.date():
            return None
        if record.derived:
            return self._derived_point(record, moment, timeframe)
        return self._plain_point(record, moment, timeframe)

    def getTimestampData(self, symbol=None, position=None, ts=None, timeframe=None):
        if symbol in (None, self.symbolName):
            symbol = self.underlyingName
        result = super().getTimestampData(symbol=symbol, position=position, ts=ts, timeframe=timeframe)
        if not result:
            return {}
        return result

    def getCurrentData(self, symbol=None, position=None):
        ts = self.getCandlePosition(position)
        if not ts:
            return {}
        field = "close"
        if not symbol:
            return {name: payload[field] for name, payload in self._snapshot(ts, None).items()}
        data = self.getTimestampData(symbol=symbol, position=position, timeframe=1)
        return {symbol: data[field]} if data else {}

    def _universe(self) -> list[str]:
        names = [self.underlyingName]
        stamp = self._currentCandle or dt.datetime.combine(self._currentDay, dt.time())
        for expiry in sorted(e for e in self.listings() if e > stamp):
            names.extend(self.option_symbols(expiry))
            names.append(option_symbol(self.symbolName, expiry, None, "SYN"))
            names.append(option_symbol(self.symbolName, expiry, None, "ATM"))
        return list(dict.fromkeys(names))

    def _universe_quotes(self, moment: dt.datetime) -> dict:
        records = {}
        for name in self._universe():
            try:
                records[name] = self.resolve(name)
            except LookupError:
                continue
        plain = {name: r for name, r in records.items() if not r.derived}
        target = ist_ms(moment)
        options = {r.key for r in plain.values() if r.instrument_type in ("CE", "PE")}
        rows, greeks = self._exact_rows(
            list(dict.fromkeys(r.key for r in plain.values())), moment.date(), target, options
        )
        out = {}
        for name, record in records.items():
            if record.derived:
                payload = self._derived_payload(record, moment, exact=True)
            else:
                row = rows.get(record.key)
                payload = (
                    self._payload(record, row, greeks.get(record.key), moment) if row is not None else None
                )
            if payload is not None:
                payload.pop("datetime", None)
                out[name] = payload
        return out

    def _snapshot(self, ts, symbols, exact=None, keys="names") -> dict:
        moment = as_moment(ts)
        if moment is None:
            return {}
        minute = moment.replace(second=0, microsecond=0)
        current = self._currentCandle
        if current is not None and minute > current:
            return {}
        if current is not None and minute.date() != current.date():
            return {}
        if symbols:
            quotes = self.exact_quotes(list(dict.fromkeys(symbols)), minute)
            return {name: quotes[name] for name in symbols if name in quotes}
        return self._universe_quotes(minute)

    def last_price(self, symbol) -> float | None:
        try:
            record = self.resolve(symbol)
        except LookupError:
            return None
        if record.derived:
            payload = self._derived_payload(record, self._currentCandle)
            return payload["close"] if payload else None
        return super().last_price(symbol)

    def _frame(self, key, instrument, days, timeframe, continuous=None):
        if getattr(instrument, "derived", False):
            return self._derived_frame(instrument, days, timeframe)
        return super()._frame(key, instrument, days, timeframe)

    def _derived_frame(self, record: DeltaRecord, days, timeframe):
        rows = []
        for day in days:
            series = self._straddle_rows(record.expiry_at, day)
            if series is None:
                continue
            for ms in series.minutes().tolist():
                payload = self._derived_payload(record, naive_ist(ms), exact=True)
                if payload is None:
                    continue
                rows.append(payload)
        if not rows:
            return None
        names = ["open", "high", "low", "close", "volume", "oi"]
        if record.instrument_type == "ATM":
            names += ["iv", "strike"]
        frame = {
            "datetime": np.array([row["datetime"] for row in rows], dtype="datetime64[us]"),
            **{
                name: np.asarray([math.nan if row.get(name) is None else row[name] for row in rows], dtype=float)
                for name in names
            },
        }
        frame = self._present_frame(frame)
        if timeframe != 1:
            frame = self._resample(frame, timeframe, record)
        data = NPYData(frame)
        data._clock = lambda: self._currentCandle
        data.update_timestamp(self._currentCandle)
        return data

    def getCandleData(self, symbol, startTime=None, endTime=None, timeframe=None, candleCount=None):
        if symbol in (None, self.symbolName):
            symbol = self.underlyingName
        if endTime is not None and self._currentCandle is not None:
            end = as_moment(endTime)
            if end is not None and end > self._currentCandle:
                endTime = self._currentCandle
        return super().getCandleData(symbol, startTime, endTime, timeframe, candleCount)

    def getDailyData(self, symbol=None):
        frame = self._delta_daily(symbol)
        if frame is None:
            return None
        import polars as pl

        return frame.filter(pl.col("date") < self._currentDay)

    def _delta_daily(self, symbol):
        try:
            record = self.resolve(symbol or self.underlyingName)
        except LookupError:
            return None
        if record.derived:
            return None
        entry = (record.symbol, self._currentDay)
        if entry in self._daily_cache:
            return self._daily_cache[entry]
        days = [d for d in self._trading_days_since(DELTA_HISTORY_START, SPOT_HISTORY_DAYS) if d < self._currentDay]
        frame = None
        data = self._frame(record.key, record, days, 1) if days else None
        if data is not None and not data.is_empty():
            import polars as pl

            minutes = data.to_polars(end=dt.datetime.combine(self._currentDay, dt.time()) - MINUTE)
            if not minutes.is_empty():
                frame = (
                    minutes.group_by(pl.col("datetime").dt.date().alias("date"))
                    .agg(
                        pl.col("open").first(),
                        pl.col("high").max(),
                        pl.col("low").min(),
                        pl.col("close").last(),
                        pl.when(pl.col("volume").is_null().any())
                        .then(None)
                        .otherwise(pl.col("volume").sum())
                        .alias("volume"),
                        pl.col("oi").last(),
                    )
                    .sort("date")
                )
        self._daily_cache = {k: v for k, v in self._daily_cache.items() if k[1] == self._currentDay}
        self._daily_cache[entry] = frame
        return frame

    def _daily_candles(self, symbol, startTime, endTime, candleCount):
        frame = self._delta_daily(symbol if symbol not in (None, self.symbolName) else self.underlyingName)
        if frame is None or frame.is_empty():
            return None
        key = ("delta", symbol, self._currentDay)
        data = self._daily_views.get(key)
        if data is None:
            import polars as pl

            data = NPYData(
                frame.with_columns(
                    (pl.col("date").cast(pl.Datetime("us")) + pl.duration(hours=23, minutes=59)).alias(
                        "datetime"
                    )
                )
            )
            data._clock = lambda: dt.datetime.combine(self._currentDay - dt.timedelta(days=1), dt.time.max)
            data.update_timestamp(dt.datetime.combine(self._currentDay - dt.timedelta(days=1), dt.time.max))
            self._daily_views = {key: data}
        last = dt.datetime.combine(self._currentDay - dt.timedelta(days=1), dt.time(23, 59, 59, 999999))
        if self._currentCandle is not None and endTime is not None:
            end = as_moment(endTime)
            endTime = min(end, self._currentCandle) if end is not None else endTime
        if endTime is None or end_later(endTime, last):
            endTime = last
        if candleCount is not None:
            return data.tail(count=candleCount, end=endTime)
        return data.get(start=startTime, end=endTime)

    @staticmethod
    def _metrics_parse_contract(symbol):
        contract = parse_symbol(symbol)
        return contract if contract[3] in {"CE", "PE"} else None

    def _metrics_reference_symbol(self, expiry):
        return option_symbol(self.symbolName, expiry, None, "SYN")

    @staticmethod
    def _metrics_pcr(chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
        from strategy.sdk.delta.delta_strategy import delta_pcr

        return delta_pcr(chain, underlying, expiry, field, strike_min, strike_max)

    def option_history(self):
        if self._option_history is None:
            from strategy.sdk.delta.delta_metrics import DeltaOptionHistory

            self._option_history = DeltaOptionHistory(self)
        return self._option_history


def _straddle_values(row):
    synthetic = row.get("synthetic") or {}
    return (*(row.get(name) for name in STRADDLE_FIELDS), *(synthetic.get(name) for name in PRICE_FIELDS))


__all__ = ["DeltaData", "DeltaFetch", "DeltaRecord"]
