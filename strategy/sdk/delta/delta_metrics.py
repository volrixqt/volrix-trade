from __future__ import annotations

import datetime as dt
import logging
import math

import numpy as np

from strategy.sdk.delta.delta_contracts import (
    DAILY_SETTLEMENT,
    EXPIRY_TYPES,
    daily_cycle_expiry,
    ist_naive,
    parse_symbol,
    select_expiries,
)
from strategy.sdk.market.data import ist_ms, naive_ist
from strategy.sdk.market.option_metrics import IV_DECIMALS
from strategy.sdk.technicals.indicators_volume import validate_length

MINUTE = dt.timedelta(minutes=1)
DAY_MINUTES = 1440
KEEP_DAYS = dt.timedelta(days=400)
DELTA_ORIGIN_MINUTES = 5 * 60 + 30
IV_FIELDS = ["iv", "raw_iv", "atm_strike", "iv_timestamp", "iv_strike", "iv_is_carried"]
IVP_FIELDS = ["ivp", "iv", "ivp_observations", "iv_timestamp", "iv_is_carried"]
NO_CARRY = (math.nan, None, math.nan)
NAN_QUOTE = {
    "atm_strike": math.nan,
    "raw_iv": math.nan,
    "call_oi": math.nan,
    "put_oi": math.nan,
    "call_volume": math.nan,
    "put_volume": math.nan,
    "call_contracts": math.nan,
    "put_contracts": math.nan,
}

log = logging.getLogger("volrix.strategy.data")


def _finite(value):
    return value is not None and isinstance(value, (int, float)) and math.isfinite(value)


def _positive(value):
    return _finite(value) and value > 0


def _midnight(day):
    return dt.datetime.combine(day, dt.time())


def _minute_index(moment, origin):
    return max(0, min(DAY_MINUTES, int((moment - origin).total_seconds() / 60)))


def _field_names(metric, field):
    if metric == "iv":
        return ["datetime", "expiry", *IV_FIELDS]
    if metric == "ivp":
        return ["datetime", "expiry", *IVP_FIELDS]
    return [
        "datetime",
        "expiry",
        f"pcr_{field}",
        f"put_{field}",
        f"call_{field}",
        "put_contracts",
        "call_contracts",
    ]


def delta_buckets(stamps, timeframe):
    import pandas as pd

    shift = pd.Timedelta(minutes=DELTA_ORIGIN_MINUTES)
    shifted = pd.to_datetime(stamps) - shift
    day = shifted.dt.floor("D")
    minutes = ((shifted - day) // pd.Timedelta(minutes=1)).astype("int64")
    return day + pd.to_timedelta(minutes // timeframe * timeframe, unit="m") + shift


def selected_expiry(listings, kind, number, moment):
    clock = moment + MINUTE
    candidates = select_expiries(listings, clock, kind, moment)
    if kind != "daily":
        return candidates[number] if number < len(candidates) else None
    cycle = daily_cycle_expiry(clock, number)
    return cycle if cycle in candidates else None


def selection_changes(listings, day):
    origin = _midnight(day)
    settlement = dt.datetime.combine(day, DAILY_SETTLEMENT)
    moments = [settlement - MINUTE, *listings.values(), *(expiry - MINUTE for expiry in listings)]
    return sorted({0, DAY_MINUTES, *(_minute_index(moment, origin) for moment in moments)})


def expiry_runs(listings, kind, number, day):
    origin = _midnight(day)
    changes = selection_changes(listings, day)
    runs = []
    for index, start in enumerate(changes[:-1]):
        expiry = selected_expiry(listings, kind, number, origin + dt.timedelta(minutes=start))
        stop = changes[index + 1]
        if runs and runs[-1][2] == expiry:
            runs[-1] = (runs[-1][0], stop, expiry)
        else:
            runs.append((start, stop, expiry))
    return runs


def chain_row(quotes, synthetic):
    by_side = {"CE": {}, "PE": {}}
    for name, quote in quotes.items():
        _, _, strike, side = parse_symbol(name)
        by_side[side][strike] = quote
    calls, puts = by_side["CE"], by_side["PE"]
    listed = sorted({*calls, *puts})
    atm = math.nan
    if listed and _positive(synthetic):
        atm = min(listed, key=lambda strike: (abs(strike - synthetic), strike))
    call_iv = _rounded_iv(calls.get(atm))
    put_iv = _rounded_iv(puts.get(atm))
    pair_iv = math.nan
    if call_iv > 0 and put_iv > 0 and math.isfinite(call_iv + put_iv):
        pair_iv = round((call_iv + put_iv) / 2, 3)
    every = [*calls.values(), *puts.values()]
    oi_complete = all(_finite(quote.get("oi")) for quote in every)
    volume_complete = all(_finite(quote.get("volume")) for quote in every)
    row = {"atm_strike": atm, "raw_iv": pair_iv}
    for prefix, chain in (("call", calls), ("put", puts)):
        legs = list(chain.values())
        row[f"{prefix}_oi"] = float(sum(leg["oi"] for leg in legs)) if oi_complete else math.nan
        row[f"{prefix}_volume"] = float(sum(leg["volume"] for leg in legs)) if volume_complete else math.nan
        row[f"{prefix}_contracts"] = len(legs)
    return row


def _rounded_iv(quote):
    value = (quote or {}).get("iv")
    return round(value, IV_DECIMALS) if _finite(value) else math.nan


def atm_pair(quotes, row, records):
    if _positive(row["raw_iv"]) or not _finite(row["atm_strike"]):
        return None
    names = [name for name in quotes if parse_symbol(name)[2] == row["atm_strike"]]
    return tuple(records[name].key for name in names) if len(names) == 2 else None


def _share(numerator, denominator, both_sides):
    return numerator / denominator if both_sides and denominator > 0 else math.nan


def metric_rows(rows, history, length):
    window = np.asarray(history[-length:], dtype=float)
    seen = int(np.isfinite(window).sum())
    ranked = len(window) == length and seen == length
    out = []
    for stamp, expiry, quote, (iv, iv_stamp, iv_strike) in rows:
        raw_iv = quote["raw_iv"]
        both_sides = quote["call_contracts"] > 0 and quote["put_contracts"] > 0
        ivp = math.nan
        if ranked and math.isfinite(iv):
            ivp = float(np.count_nonzero(window < iv) * 100 / length)
        out.append(
            {
                "datetime": stamp,
                "expiry": expiry,
                "raw_iv": raw_iv,
                "iv": iv,
                "iv_timestamp": iv_stamp,
                "iv_strike": iv_strike,
                "iv_is_carried": bool(math.isfinite(iv) and not math.isfinite(raw_iv)),
                "atm_strike": quote["atm_strike"],
                "ivp": ivp,
                "ivp_observations": seen,
                "call_oi": quote["call_oi"],
                "put_oi": quote["put_oi"],
                "call_volume": quote["call_volume"],
                "put_volume": quote["put_volume"],
                "call_contracts": quote["call_contracts"],
                "put_contracts": quote["put_contracts"],
                "pcr_oi": _share(quote["put_oi"], quote["call_oi"], both_sides),
                "pcr_volume": _share(quote["put_volume"], quote["call_volume"], both_sides),
            }
        )
    return out


def _close_group(group, min_count):
    last = group.iloc[-1].copy()
    for name in ("put_volume", "call_volume"):
        last[name] = group[name].sum(min_count=min_count)
    every_minute_paired = group.call_contracts.gt(0).all() and group.put_contracts.gt(0).all()
    last["pcr_volume"] = (
        last.put_volume / last.call_volume if last.call_volume > 0 and every_minute_paired else np.nan
    )
    return last


def resample(frame, timeframe):
    import pandas as pd

    if timeframe == 1 or not len(frame):
        return frame
    if timeframe == "D":
        closed = [
            _close_group(group, DAY_MINUTES) for _, group in frame.groupby(frame.datetime.dt.date, sort=True)
        ]
        daily = pd.DataFrame(closed, columns=frame.columns)
        daily["datetime"] = daily.datetime.dt.normalize() + pd.Timedelta(days=1)
        return daily
    frame = frame.copy()
    frame["bucket"] = delta_buckets(frame.datetime, timeframe).to_numpy()
    closed = [
        _close_group(group, len(group))
        for _, group in frame.groupby("bucket", sort=True)
        if len(group) == timeframe and group.expiry.nunique(dropna=False) == 1
    ]
    return pd.DataFrame(closed, columns=frame.columns)


class DeltaOptionHistory:
    def __init__(self, data):
        self.data = data
        self.quotes = {}
        self.runs = {}
        self.first = {}
        self.series = {}
        self.warned = False

    def forget_today(self):
        day = self.data._currentDay
        self.quotes = {key: value for key, value in self.quotes.items() if key[1] != day}
        self.runs = {key: value for key, value in self.runs.items() if key[2] != day}
        self.first.pop(day, None)
        self.series = {}

    def _first_quotes(self, day):
        data = self.data
        today = day == data._currentDay
        if not today and day in self.first:
            return self.first[day]
        origin = _midnight(day)
        limit = ist_ms(data._currentCandle) if today and data._currentCandle is not None else None
        found = {}
        for expiry in data.listings():
            if expiry <= origin:
                continue
            keys = []
            for name in data.option_symbols(expiry):
                try:
                    keys.append(data.resolve(name).key)
                except LookupError:
                    continue
            first = None
            for series in data._candles(list(dict.fromkeys(keys)), day) if keys else ():
                minutes = series.minutes()
                if limit is not None:
                    minutes = minutes[minutes <= limit]
                if len(minutes) and (first is None or int(minutes[0]) < first):
                    first = int(minutes[0])
            if first is not None:
                found[expiry] = naive_ist(first)
        if not today:
            self.first = {k: v for k, v in self.first.items() if k >= day - KEEP_DAYS}
            self.first[day] = found
        return found

    def _expiry_runs(self, kind, number, day):
        key = (kind, number, day)
        today = day == self.data._currentDay
        if not today and key in self.runs:
            return self.runs[key]
        runs = expiry_runs(self._first_quotes(day), kind, number, day)
        if not today:
            self.runs = {k: v for k, v in self.runs.items() if k[2] >= day - KEEP_DAYS}
            self.runs[key] = runs
        return runs

    def _quotes(self, expiry, day):
        data = self.data
        key = (expiry, day)
        entry = self.quotes.get(key)
        today = day == data._currentDay
        if entry is not None and entry["complete"]:
            return entry["rows"]
        if entry is None:
            entry = self.quotes[key] = {"rows": {}, "done": -1, "complete": False, "waiting": {}, "filled": []}
        names = data.option_symbols(expiry) if expiry is not None else []
        if not names:
            if expiry is not None and expiry < _midnight(data._currentDay):
                self._warn_expired()
            entry["complete"] = not today
            return entry["rows"]
        records = {}
        for name in names:
            try:
                records[name] = data.resolve(name)
            except LookupError:
                continue
        keys = list(dict.fromkeys(record.key for record in records.values()))
        origin = _midnight(day)
        limit = data._currentCandle if today else None
        self.fill_waiting(entry, expiry, day, records)
        stamps = set()
        for series in data._candles(keys, day):
            stamps.update(series.minutes().tolist())
        for moment in sorted(naive_ist(ms) for ms in stamps):
            minute = int((moment - origin).total_seconds() // 60)
            if minute <= entry["done"] or not 0 <= minute < DAY_MINUTES:
                continue
            if limit is not None and moment > limit:
                break
            quotes = data.exact_quotes(list(records), moment)
            if quotes:
                row = chain_row(quotes, data.synthetic_price(expiry, moment, "close"))
                entry["rows"][minute] = row
                pair = atm_pair(quotes, row, records) if today else None
                if pair is not None:
                    entry["waiting"][minute] = pair
            entry["done"] = minute
        if limit is not None:
            entry["done"] = max(entry["done"], int((limit - origin).total_seconds() // 60))
        entry["complete"] = not today
        self.quotes = {k: v for k, v in self.quotes.items() if k[1] >= day - KEEP_DAYS}
        return entry["rows"]

    def fill_waiting(self, entry, expiry, day, records):
        waiting = entry["waiting"]
        if not waiting:
            return
        data = self.data
        keys = sorted({key for pair in waiting.values() for key in pair})
        greeks = dict(zip(keys, data._greek_rows(keys, day), strict=True))
        for minute, pair in sorted(waiting.items()):
            moment = _midnight(day) + dt.timedelta(minutes=minute)
            found = (greeks[key].row_at(ist_ms(moment)) for key in pair)
            if not all(row is not None and _rounded_iv({"iv": row[0]}) > 0 for row in found):
                continue
            quotes = data.exact_quotes(list(records), moment)
            row = chain_row(quotes, data.synthetic_price(expiry, moment, "close"))
            entry["rows"][minute] = row
            entry["filled"].append(minute)
            pair = atm_pair(quotes, row, records)
            if pair is None:
                del waiting[minute]
            else:
                waiting[minute] = pair

    def refilled(self, expiries, day, seen):
        first = None
        for expiry in expiries:
            self._quotes(expiry, day)
            filled = self.quotes[(expiry, day)]["filled"]
            fresh = filled[seen.get(expiry, 0) :]
            seen[expiry] = len(filled)
            if fresh:
                first = min(fresh) if first is None else min(first, *fresh)
        return first

    def _warn_expired(self):
        if self.warned:
            return
        self.warned = True
        log.warning(
            "Delta option metrics for %s: an earlier expiry's contracts aren't in today's product list, so "
            "its minutes have no ATM IV, PCR or IVP observation.",
            self.data.symbolName,
        )

    def _day(self, kind, number, day, carry, materialize, stop=None):
        origin = _midnight(day)
        rows = []
        expiry = None
        for start, end, expiry in self._expiry_runs(kind, number, day):
            quotes = self._quotes(expiry, day) if expiry is not None else {}
            last = end if stop is None else min(end, stop + 1)
            minutes = range(start, last) if materialize else sorted(m for m in quotes if start <= m < last)
            for minute in minutes:
                quote = quotes.get(minute, NAN_QUOTE)
                stamp = origin + dt.timedelta(minutes=minute)
                if math.isfinite(quote["raw_iv"]):
                    carry[expiry] = (quote["raw_iv"], stamp, quote["atm_strike"])
                if materialize:
                    rows.append((stamp, expiry, quote, carry.get(expiry, NO_CARRY)))
            if stop is not None and end > stop:
                break
        return rows, carry.get(expiry, NO_CARRY)[0]

    def _build(self, kind, number, length, start_day):
        data = self.data
        today = data._currentDay
        key = (kind, number, length, start_day)
        state = self.series.get(key)
        if state is None or state["today"] != today:
            days = list(data.allTradingDays)
            lead = [d for d in days if d < start_day][-length:]
            window = [d for d in days if start_day <= d < today]
            carry, history, past = {}, [], []
            for index, day in enumerate([*lead, *window]):
                materialize = day >= start_day or index == len(lead) - 1
                rows, closing_iv = self._day(kind, number, day, carry, materialize)
                if materialize:
                    past.extend(metric_rows(rows, history, length))
                history.append(closing_iv)
            state = {
                "today": today,
                "carry": carry,
                "history": history,
                "past": past,
                "rows": [],
                "next": 0,
                "filled": {},
            }
            self.series = {k: v for k, v in self.series.items() if v["today"] == today}
            self.series[key] = state
        current = data._currentCandle
        if current is not None and current.date() == today and start_day <= today:
            stop = int((current - _midnight(today)).total_seconds() // 60)
            changed = self.refilled(state["filled"], today, state["filled"])
            start = state["next"] if changed is None else min(state["next"], changed)
            if stop >= start:
                rows, _ = self._day(kind, number, today, dict(state["carry"]), True, stop)
                del state["rows"][start:]
                state["rows"].extend(metric_rows(rows[start:], state["history"], length))
                state["next"] = stop + 1
                for expiry in {row[1] for row in rows if row[1] is not None}:
                    state["filled"].setdefault(expiry, len(self.quotes[(expiry, today)]["filled"]))
        return state["past"] + state["rows"]

    def read(
        self,
        metric,
        timeframe=1,
        expiry_type="daily",
        expiry_number=0,
        length=252,
        startTime=None,
        endTime=None,
        candleCount=None,
        field="oi",
    ):
        import pandas as pd

        length = validate_length(length)
        timeframe = "D" if timeframe == "D" else validate_length(timeframe)
        if timeframe != "D" and timeframe > DAY_MINUTES:
            raise ValueError("timeframe must be at most 1440")
        kind = "all" if expiry_type == "nearest" else expiry_type
        if kind not in EXPIRY_TYPES:
            raise ValueError("Invalid Delta expiry_type")
        if isinstance(expiry_number, bool) or not isinstance(expiry_number, int) or expiry_number < 0:
            raise ValueError("expiry_number must be non-negative")
        if field not in {"oi", "volume"}:
            raise ValueError("PCR field must be oi or volume")
        if candleCount is not None:
            candleCount = validate_length(candleCount)
        data = self.data
        until = data._currentCandle
        if endTime is not None:
            until = min(ist_naive(pd.Timestamp(endTime).to_pydatetime()), until)
        if startTime is None:
            since = _midnight(data._currentDay)
        else:
            since = ist_naive(pd.Timestamp(startTime).to_pydatetime())
        if since > until:
            raise ValueError("startTime must not exceed completed candle")
        names = _field_names(metric, field)
        empty = {name: np.array([]) for name in names}
        rows = self._build(kind, expiry_number, length if metric == "ivp" else 1, since.date())
        if not rows:
            return empty
        frame = pd.DataFrame(rows)
        frame["datetime"] = pd.to_datetime(frame.datetime)
        frame = resample(frame, timeframe)
        if not len(frame):
            return empty
        frame = frame[(frame.datetime >= since) & (frame.datetime <= until)]
        if candleCount is not None:
            frame = frame.tail(candleCount)
        return {name: frame[name].to_numpy(copy=True) for name in names}


__all__ = ["DeltaOptionHistory", "delta_buckets"]
