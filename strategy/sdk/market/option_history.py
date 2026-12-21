from __future__ import annotations

import datetime as dt
import logging
import math

import numpy as np

from strategy.sdk.market import candles as grid
from strategy.sdk.market import expiries as listed_expiries
from strategy.sdk.technicals.indicators_volume import validate_length

IV_FIELDS = ["iv", "raw_iv", "atm_strike", "iv_timestamp", "iv_strike", "iv_is_carried"]
IVP_FIELDS = ["ivp", "iv", "ivp_observations", "iv_timestamp", "iv_is_carried"]
METRICS = ("iv", "ivp", "pcr")
EXPIRY_TYPES = ("monthly", "weekly", "nearest")
PCR_FIELDS = ("oi", "volume")
CARRY_DAYS = 250
SCALE = 10_000
IST_OFFSET = dt.timedelta(hours=5, minutes=30)
EPOCH = dt.datetime(1970, 1, 1)
IST_MS = 19_800_000
MINUTE_MS = 60_000
MINUTE_NS = np.timedelta64(60_000_000_000, "ns")
DAY_MINUTES = 1440
TOTALS = ("put_oi", "call_oi", "put_volume", "call_volume")
CONTRACTS = ("put_contracts", "call_contracts")
NO_IV = (math.nan, None, math.nan)

log = logging.getLogger("volrix.strategy.data")


def _finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def _timestamp(value):
    import pandas as pd

    result = pd.Timestamp(value)
    if pd.isna(result):
        raise ValueError("A valid timestamp is required")
    if result.tzinfo is not None:
        result = result.tz_convert("Asia/Kolkata").tz_localize(None)
    return result


def _ms_of(moment):
    return int((moment - IST_OFFSET - EPOCH).total_seconds() * 1000)


def columns(metric, field="oi"):
    if metric == "iv":
        fields = IV_FIELDS
    elif metric == "ivp":
        fields = IVP_FIELDS
    else:
        fields = [f"pcr_{field}", f"put_{field}", f"call_{field}", "put_contracts", "call_contracts"]
    return ["datetime", "expiry", *fields]


def _iv_ticks(value):
    return round(value * SCALE) if _finite(value) else 0


def _check_read(metric, timeframe, expiry_type, expiry_number, length, candleCount, field):
    if metric not in METRICS:
        raise ValueError("Unknown option metric")
    length = validate_length(length)
    if timeframe != "D":
        timeframe = validate_length(timeframe)
        if timeframe > 1440:
            raise ValueError("timeframe must be at most 1440 minutes")
    if expiry_type not in EXPIRY_TYPES:
        raise ValueError("expiry_type must be monthly, weekly or nearest")
    if isinstance(expiry_number, bool) or not isinstance(expiry_number, int) or expiry_number < 0:
        raise ValueError("expiry_number must be a non-negative integer")
    if field not in PCR_FIELDS:
        raise ValueError("PCR field must be oi or volume")
    return length, timeframe, None if candleCount is None else validate_length(candleCount)


def _filled(valid):
    positions = np.where(valid, np.arange(len(valid)), -1)
    return np.maximum.accumulate(positions) if len(positions) else positions


def _carry(values, filled, seed):
    if not len(values):
        return values
    return np.where(filled >= 0, values[np.maximum(filled, 0)], seed)


def _window_sums(values, offset, count, width):
    window = values[offset : offset + count * width].reshape(count, width)
    sums = window.sum(axis=1)
    sums[np.isnan(window).any(axis=1)] = math.nan
    return sums


def _all_positive(values, offset, count, width):
    return (values[offset : offset + count * width].reshape(count, width) > 0).all(axis=1)


class Layout:
    def __init__(self, legs):
        self.legs = legs
        self.keys = [leg[2] for leg in legs]
        strikes = sorted({leg[0] for leg in legs})
        self.strikes = np.asarray(strikes, dtype=float)
        row_of = {strike: row for row, strike in enumerate(strikes)}
        self.rows = np.asarray([row_of[leg[0]] for leg in legs], dtype=np.int64)
        self.puts = np.asarray([leg[1] == "PE" for leg in legs], dtype=bool)
        named = {(leg[0], leg[1]): leg[2] for leg in legs}
        self.pairs = [(named.get((strike, "CE")), named.get((strike, "PE"))) for strike in strikes]


class Session:
    def __init__(self):
        self.layout = None
        self.done = -1
        self.stamps = np.empty(0, dtype=np.int64)
        self.time = np.empty(0, dtype=np.int64)
        self.atm = np.empty(0)
        self.totals = {name: np.empty(0) for name in TOTALS}
        self.contracts = {name: np.empty(0, dtype=np.int64) for name in CONTRACTS}
        self.atm_keys = []
        self.raw_iv = np.empty(0)
        self.recheck = None
        self.gaps = []
        self.watched = {}
        self.looked = None

    def __len__(self):
        return len(self.stamps)

    def extend(self, series, limit):
        layout = self.layout
        spans = []
        for leg, item in enumerate(series):
            if not len(item):
                continue
            minutes = item.minutes()
            low = int(minutes.searchsorted(self.done, "right"))
            high = len(minutes) if limit is None else int(minutes.searchsorted(limit, "right"))
            if high > low:
                spans.append((leg, item, low, high))
        if not spans:
            return
        minutes = np.concatenate([item.minutes()[low:high] for _, item, low, high in spans])
        stamps = np.unique(minutes)
        count = len(stamps)
        slot = stamps.searchsorted(minutes)
        legs = np.repeat([span[0] for span in spans], [span[3] - span[2] for span in spans])
        values = [item.columns(slice(low, high), missing_oi=math.nan) for _, item, low, high in spans]
        close = np.concatenate([value[3] for value in values])
        volume = np.concatenate([value[4] for value in values])
        volume[np.isnan(volume)] = 0.0
        oi = np.concatenate([value[5] for value in values])
        puts = layout.puts[legs]
        rows = layout.rows[legs]
        totals, contracts = {}, {}
        for side, chosen in (("put", puts), ("call", ~puts)):
            totals[f"{side}_oi"] = np.bincount(slot[chosen], weights=oi[chosen], minlength=count)
            totals[f"{side}_volume"] = np.bincount(slot[chosen], weights=volume[chosen], minlength=count)
            contracts[f"{side}_contracts"] = np.bincount(slot[chosen], minlength=count).astype(np.int64)
        shape = (len(layout.strikes), count)
        ticks = np.rint(close * SCALE)
        call_ticks, put_ticks = np.zeros(shape), np.zeros(shape)
        has_call, has_put = np.zeros(shape, dtype=bool), np.zeros(shape, dtype=bool)
        call_ticks[rows[~puts], slot[~puts]] = ticks[~puts]
        put_ticks[rows[puts], slot[puts]] = ticks[puts]
        has_call[rows[~puts], slot[~puts]] = True
        has_put[rows[puts], slot[puts]] = True
        paired = has_call & has_put
        found = paired.any(axis=0)
        columns = np.arange(count)
        strike_ticks = np.rint(layout.strikes * SCALE)
        reference = np.where(paired, np.abs(call_ticks - put_ticks), np.inf).argmin(axis=0)
        forward = strike_ticks[reference] + call_ticks[reference, columns] - put_ticks[reference, columns]
        nearest = np.where(paired, np.abs(strike_ticks[:, None] - forward), np.inf).argmin(axis=0)
        atm = np.where(found, layout.strikes[nearest], math.nan)
        self.atm_keys.extend(
            layout.pairs[row] if hit else None
            for row, hit in zip(nearest.tolist(), found.tolist(), strict=True)
        )
        self.stamps = np.concatenate([self.stamps, stamps])
        self.time = np.concatenate([self.time, (stamps + IST_MS) // MINUTE_MS % DAY_MINUTES])
        self.atm = np.concatenate([self.atm, atm])
        for name in TOTALS:
            self.totals[name] = np.concatenate([self.totals[name], totals[name]])
        for name in CONTRACTS:
            self.contracts[name] = np.concatenate([self.contracts[name], contracts[name]])
        self.done = int(stamps[-1])

    def fill_gaps(self, data, day):
        if not self.gaps:
            return
        look = _read_state(data)
        if look == self.looked and all(item.revision == seen for item, seen in self.watched.values()):
            return
        keys = sorted({key for i in self.gaps for key in self.atm_keys[i]})
        greeks = dict(zip(keys, data._greek_rows(keys, day), strict=True))
        left = []
        for i in self.gaps:
            value = _pair_iv(greeks, self.atm_keys[i], int(self.stamps[i]))
            if math.isnan(value):
                left.append(i)
            else:
                self.raw_iv[i] = value
        self.gaps = left
        self.watched = {key: (item, item.revision) for key, item in greeks.items()}
        self.looked = look

    def raw_ivs(self, data, day):
        if day == data._currentDay:
            self.fill_gaps(data, day)
        start = len(self.raw_iv)
        if self.recheck is not None and self.recheck < start:
            start = self.recheck
            self.raw_iv = self.raw_iv[:start]
        self.recheck = None
        if start == len(self.stamps):
            return self.raw_iv
        live = day == data._currentDay
        values = np.full(len(self.stamps) - start, math.nan)
        wanted = [(i, pair) for i, pair in enumerate(self.atm_keys[start:], start) if pair is not None]
        if wanted:
            keys = sorted({key for _, pair in wanted for key in pair})
            greeks = dict(zip(keys, data._greek_rows(keys, day), strict=True))
            for i, pair in wanted:
                ms = int(self.stamps[i])
                value = values[i - start] = _pair_iv(greeks, pair, ms)
                if not live or self.recheck is not None or not math.isnan(value):
                    continue
                if _greeks_due(data, ms, (greeks[key] for key in pair)):
                    self.recheck = i
                else:
                    self.gaps.append(i)
                    self.watched.update({key: (greeks[key], greeks[key].revision) for key in pair})
                    self.looked = _read_state(data)
        self.raw_iv = np.concatenate([self.raw_iv, values])
        return self.raw_iv


def _read_state(data):
    return data._currentCandle, getattr(data, "_minute_ready", None)


def _pair_iv(greeks, pair, ms):
    call_iv, put_iv = (_iv_ticks(greeks[key].field_at(ms, 0)) for key in pair)
    return (call_iv + put_iv) / (2 * SCALE) if call_iv > 0 and put_iv > 0 else math.nan


def _greeks_due(data, ms, series):
    pending = getattr(data, "_greeks_pending", None)
    if callable(pending) and pending(ms):
        return True
    return any(item.last() < ms for item in series)


class OptionHistory:
    def __init__(self, data):
        self.data = data
        self.sessions = {}
        self.today = {}
        self.daily = {}
        self.listed = {}
        self.carried = {}
        self.warned = False

    def forget_today(self):
        day = self.data._currentDay
        self.today = {}
        self.daily = {key: value for key, value in self.daily.items() if key[1] != day}
        self.carried = {key: value for key, value in self.carried.items() if key[1] != day}
        self.sessions = {key: value for key, value in self.sessions.items() if key[1] != day}

    @property
    def origin(self):
        return grid.minute_of_day(grid.MCX_ORIGIN if self.data.kind == "mcx" else grid.NSE_ORIGIN)

    def _kind(self, expiry_type):
        kind = self.data.kind
        if expiry_type == "nearest":
            return expiry_type
        if kind == "stock" and expiry_type == "weekly":
            raise ValueError("Stock F&O supports monthly or nearest expiry")
        if kind == "mcx" and expiry_type == "weekly":
            return "monthly"
        return expiry_type

    def _known_expiries(self, day):
        data = self.data
        today = data._currentDay
        found = set(data._option_expiries())
        if day < today:
            if day not in self.listed:
                market = listed_expiries.CALENDAR_MARKETS.get(data.segment)
                source = data._expiry_source
                rows = None
                if source is not None and market is not None:
                    rows = source.listed(market, data._root, day, today - dt.timedelta(days=1), "OPTIONS")
                self.listed[day] = {
                    e.day for e in rows or () if "OPTIONS" in e.contract_types and e.status != "cancelled"
                }
            found |= self.listed[day]
        return sorted(found)

    def _slots(self, day):
        data = self.data
        known = self._known_expiries(day)
        upcoming = [e for e in known if e >= day]
        if data.kind == "stock":
            return [], upcoming[: listed_expiries.STOCK_RANKS]
        monthly = [e for e in listed_expiries.last_per_month(known) if e >= day]
        if data.kind == "mcx":
            return [], monthly[: listed_expiries.MCX_MONTHLY_RANKS]
        weekly = [] if data.symbolName in listed_expiries.MONTHLY_ONLY_INDICES else upcoming
        return weekly[: listed_expiries.WEEKLY_RANKS], monthly[: listed_expiries.MONTHLY_RANKS]

    def _expiries_on(self, day, kind):
        weekly, monthly = self._slots(day)
        if kind == "nearest":
            return sorted({*weekly, *monthly})
        return monthly if kind == "monthly" else weekly

    def _expiry(self, day, kind, number):
        found = self._expiries_on(day, kind)
        return found[number] if number < len(found) else None

    def _legs(self, expiry):
        chain = None if expiry is None else self.data._chain(expiry)
        if chain is None:
            return []
        return [
            (float(row.strike), side, instrument.key)
            for row in chain.rows
            for side, instrument in (("CE", row.ce), ("PE", row.pe))
            if instrument is not None
        ]

    def _session(self, expiry, day):
        key = (expiry, day)
        live = day == self.data._currentDay
        if not live and key in self.sessions:
            return self.sessions[key]
        legs = self._legs(expiry)
        if not legs:
            session = Session()
            if not live:
                self.sessions[key] = session
            return session
        session = self._rows(key, legs, day, live)
        if not live:
            self.sessions[key] = session
        return session

    def _rows(self, key, legs, day, live):
        data = self.data
        session = None
        if live:
            self.today = {k: v for k, v in self.today.items() if k[1] == day}
            session = self.today.get(key)
        if session is None:
            session = Session()
        if session.layout is None or session.layout.legs != legs:
            session.layout = Layout(legs)
        limit = _ms_of(data._currentCandle) if live and data._currentCandle is not None else None
        session.extend(data._candles(session.layout.keys, day), limit)
        if live:
            self.today[key] = session
        return session

    def _last_valid(self, expiry, day):
        key = (expiry, day)
        if key not in self.daily:
            session = self._session(expiry, day)
            found = NO_IV
            if len(session):
                raw = session.raw_ivs(self.data, day)
                valid = np.flatnonzero(~np.isnan(raw) & (raw > 0))
                if len(valid):
                    last = valid[-1]
                    stamp = dt.datetime.combine(day, dt.time()) + dt.timedelta(
                        minutes=int(session.time[last])
                    )
                    found = (float(raw[last]), stamp, float(session.atm[last]))
            self.daily[key] = found
        return self.daily[key]

    def _prior_days(self, day, count):
        if not count:
            return []
        return [d for d in self.data.allTradingDays if d < day][-count:]

    def _known_chain(self, expiry):
        if self.data._chain(expiry) is not None:
            return True
        if not self.warned:
            self.warned = True
            log.warning(
                "Option metrics for %s: the %s chain is no longer listed, so its ATM IV can't be read for IVP "
                "or a carried IV.",
                self.data.symbolName,
                expiry.isoformat(),
            )
        return False

    def _carried(self, expiry, day):
        key = (expiry, day)
        if key in self.carried:
            return self.carried[key]
        found = NO_IV
        if expiry is not None and self._known_chain(expiry):
            searched = []
            for prior in [day, *reversed(self._prior_days(day, CARRY_DAYS))]:
                known = self.carried.get((expiry, prior))
                if known is not None:
                    found = known
                    break
                searched.append(prior)
                candidate = self._last_valid(expiry, prior)
                if math.isfinite(candidate[0]):
                    found = candidate
                    break
            self.carried.update(dict.fromkeys(((expiry, prior) for prior in searched), found))
        self.carried[key] = found
        return found

    def _seed(self, expiry, day):
        previous = self._prior_days(day, 1)
        return self._carried(expiry, previous[0]) if previous else NO_IV

    def _ivp_history(self, day, kind, number, length):
        priors = self._prior_days(day, length)
        return np.array([self._carried(self._expiry(d, kind, number), d)[0] for d in priors], dtype=float)

    def _day_rows(self, day, kind, number, length, timeframe, include_iv):
        expiry = self._expiry(day, kind, number)
        session = self._session(expiry, day) if expiry is not None else None
        if session is None or not len(session):
            return None
        time = session.time
        first = max(self.origin, int(time.min()))
        last = int(time.max())
        data = self.data
        if day == data._currentDay and data._currentCandle is not None:
            last = max(last, grid.minute_of_day(data._currentCandle))
        size = last - first + 1
        offset, count, width = self._buckets(first, size, timeframe)
        if count <= 0:
            return None
        kept = time >= first
        slots = time[kept] - first
        gapless = len(slots) == size

        def spread(values):
            if gapless:
                return values[kept]
            out = np.full(size, math.nan)
            out[slots] = values[kept]
            return out

        ends = offset + width * np.arange(1, count + 1) - 1
        midnight = np.datetime64(day, "ns")
        minutes = np.arange(first, last + 1)
        stamps = midnight + minutes * MINUTE_NS
        rows = {
            "datetime": stamps[ends],
            "expiry": np.full(count, np.datetime64(expiry, "ns")),
        }
        if timeframe == "D":
            rows["datetime"] = np.full(count, midnight + np.timedelta64(1, "D"))
        if include_iv:
            atm = spread(session.atm)
            raw = spread(session.raw_ivs(data, day))
            valid = ~np.isnan(raw) & (raw > 0)
            raw = np.where(valid, raw, math.nan)
            needs_seed = not valid.any() or not valid[0]
            seed_iv, seed_time, seed_strike = self._seed(expiry, day) if needs_seed else NO_IV
            filled = _filled(valid)
            iv = _carry(raw, filled, seed_iv)
            seed_stamp = np.datetime64("NaT", "ns") if seed_time is None else np.datetime64(seed_time, "ns")
            rows["iv"] = iv[ends]
            rows["raw_iv"] = raw[ends]
            rows["atm_strike"] = atm[ends]
            rows["iv_timestamp"] = _carry(stamps, filled, seed_stamp)[ends]
            rows["iv_strike"] = _carry(atm, filled, seed_strike)[ends]
            rows["iv_is_carried"] = np.isnan(raw[ends]) & ~np.isnan(iv[ends])
            ivp = np.full(count, math.nan)
            observations = 0
            if length:
                prior = self._ivp_history(day, kind, number, length)
                finite = np.isfinite(prior)
                observations = int(finite.sum())
                if len(prior) == length and finite.all():
                    ivp = np.searchsorted(np.sort(prior), iv[ends], side="left") * 100.0 / length
                    ivp[np.isnan(iv[ends])] = math.nan
            rows["ivp"] = ivp
            rows["ivp_observations"] = np.full(count, observations, dtype=np.int64)
            return rows
        put_contracts = spread(session.contracts["put_contracts"])
        call_contracts = spread(session.contracts["call_contracts"])
        put_oi, call_oi = (spread(session.totals[name])[ends] for name in ("put_oi", "call_oi"))
        put_volume, call_volume = (
            _window_sums(spread(session.totals[name]), offset, count, width)
            for name in ("put_volume", "call_volume")
        )
        rows["put_contracts"] = put_contracts[ends]
        rows["call_contracts"] = call_contracts[ends]
        rows["put_oi"], rows["call_oi"] = put_oi, call_oi
        rows["put_volume"], rows["call_volume"] = put_volume, call_volume
        oi_valid = (rows["put_contracts"] > 0) & (rows["call_contracts"] > 0) & (call_oi > 0)
        volume_valid = (
            _all_positive(put_contracts, offset, count, width)
            & _all_positive(call_contracts, offset, count, width)
            & (call_volume > 0)
            & ~np.isnan(put_volume)
        )
        with np.errstate(divide="ignore", invalid="ignore"):
            rows["pcr_oi"] = np.where(oi_valid, put_oi / call_oi, math.nan)
            rows["pcr_volume"] = np.where(volume_valid, put_volume / call_volume, math.nan)
        return rows

    def _buckets(self, first, size, timeframe):
        if size <= 0:
            return 0, 0, 1
        if timeframe == "D":
            return 0, 1, size
        if timeframe == 1:
            return 0, size, 1
        origin = self.origin
        begin = origin - (origin - first) // timeframe * timeframe
        return begin - first, (first + size - begin) // timeframe, timeframe

    def read(
        self,
        metric,
        timeframe=1,
        expiry_type="monthly",
        expiry_number=0,
        length=252,
        startTime=None,
        endTime=None,
        candleCount=None,
        field="oi",
    ):
        import pandas as pd

        length, timeframe, candleCount = _check_read(
            metric, timeframe, expiry_type, expiry_number, length, candleCount, field
        )
        kind = self._kind(expiry_type)
        data = self.data
        current = _timestamp(data._currentCandle)
        end = current if endTime is None else min(_timestamp(endTime), current)
        start = pd.Timestamp(data._currentDay) if startTime is None else _timestamp(startTime)
        if start > end:
            raise ValueError("startTime must not exceed endTime or the current candle")
        wanted = columns(metric, field)
        days = [d for d in data.allTradingDays if start.date() <= d <= data._currentDay]
        parts = []
        for day in days:
            rows = self._day_rows(
                day, kind, expiry_number, length if metric == "ivp" else 0, timeframe, metric != "pcr"
            )
            if rows is not None:
                parts.append(rows)
        if not parts:
            return {name: np.array([]) for name in wanted}
        found = {name: np.concatenate([part[name] for part in parts]) for name in wanted}
        stamps = found["datetime"]
        chosen = np.flatnonzero((stamps >= start.to_datetime64()) & (stamps <= end.to_datetime64()))
        if candleCount is not None:
            chosen = chosen[-candleCount:]
        return {name: found[name][chosen] for name in wanted}


__all__ = ["OptionHistory", "columns"]
