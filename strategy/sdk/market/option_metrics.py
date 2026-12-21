from __future__ import annotations

import datetime as dt
import re
from collections import deque
from collections.abc import Mapping

import numpy as np

from strategy.sdk.base.support import validate_length

OPTION = re.compile(
    r"^(?P<underlying>.+?)(?P<expiry>\d{2}[A-Z]{3}\d{2})(?P<strike>\d+(?:\.\d+)?)(?P<side>CE|PE)$"
)
IV_DECIMALS = 4
SIDES = ("CE", "PE")
PCR_FIELDS = ("oi", "volume")
SAMPLINGS = ("daily", "bar")
NO_IV = (np.nan, None, np.nan)


def option_contract(symbol):
    found = OPTION.fullmatch(symbol)
    if not found:
        return None
    underlying, expiry, strike, side = found.group("underlying", "expiry", "strike", "side")
    return underlying, dt.datetime.strptime(expiry, "%d%b%y").date(), float(strike), side


def _valid_bound(bound):
    if isinstance(bound, (bool, np.bool_)):
        return False
    if not isinstance(bound, (int, float, np.integer, np.floating)):
        return False
    return bool(np.isfinite(bound)) and bound >= 0


def _root(underlying):
    if isinstance(underlying, str) and underlying.strip():
        return underlying.strip().upper()
    raise ValueError("underlying must be a non-empty symbol")


def _expiry_day(expiry):
    if expiry is None:
        return None
    import pandas as pd

    if not isinstance(expiry, (str, dt.date, np.datetime64, pd.Timestamp)):
        raise ValueError("expiry must be a date, ISO date string, or None")
    moment = pd.Timestamp(expiry)
    if pd.isna(moment):
        raise ValueError("expiry must be a valid date")
    return moment.date()


def _strike_range(strike_min, strike_max):
    if any(bound is not None and not _valid_bound(bound) for bound in (strike_min, strike_max)):
        raise ValueError("PCR strike bounds must be finite non-negative numbers")
    if strike_min is not None and strike_max is not None and strike_min > strike_max:
        raise ValueError("strike_min must not exceed strike_max")
    low = -np.inf if strike_min is None else strike_min
    high = np.inf if strike_max is None else strike_max
    return low, high


def _count(payload, field):
    if not isinstance(payload, Mapping):
        raise ValueError("Option snapshot payloads must be mappings")
    raw = payload.get(field)
    try:
        value = np.nan if raw is None else float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"PCR {field} must be numeric") from exc
    if np.isinf(value) or value < 0:
        raise ValueError(f"PCR {field} must be non-negative and finite")
    return value


def pcr(chain, underlying, expiry, field="oi", strike_min=None, strike_max=None):
    root = _root(underlying)
    if field not in PCR_FIELDS:
        raise ValueError("PCR field must be 'oi' or 'volume'")
    day = _expiry_day(expiry)
    low, high = _strike_range(strike_min, strike_max)
    chain = chain() if callable(chain) else chain
    if not isinstance(chain, Mapping):
        raise ValueError("chain must be a symbol-to-payload mapping from getMultiData()")
    sums = dict.fromkeys(SIDES, 0.0)
    seen = dict.fromkeys(SIDES, 0)
    gaps = 0
    for symbol, payload in chain.items():
        contract = option_contract(str(symbol))
        if contract is None or contract[0] != root:
            continue
        if day is not None and contract[1] != day:
            continue
        strike, side = contract[2], contract[3]
        if strike < low or strike > high:
            continue
        seen[side] += 1
        value = _count(payload, field)
        gaps += bool(np.isnan(value))
        sums[side] += value
    usable = seen["CE"] > 0 and seen["PE"] > 0 and gaps == 0 and sums["CE"] > 0
    return {
        "PCR": sums["PE"] / sums["CE"] if usable else np.nan,
        "put_total": sums["PE"],
        "call_total": sums["CE"],
        "put_contracts": seen["PE"],
        "call_contracts": seen["CE"],
        "missing_contracts": gaps,
    }


def _iv(value):
    if value is None:
        return np.nan
    value = float(value)
    if value < 0 or np.isinf(value):
        raise ValueError("IV observations must be non-negative and finite")
    return value if value > 0 else np.nan


def _iv_decimals(handler, moment):
    hook = getattr(handler, "_metrics_iv_decimals", None)
    return hook(moment) if callable(hook) else IV_DECIMALS


def _no_expiry(expiry):
    import pandas as pd

    return expiry is None or expiry is False or pd.isna(expiry)


def _seed_history(iv_history, sampling, handler):
    import pandas as pd

    if not isinstance(iv_history, Mapping):
        raise ValueError("iv_history must map observation dates/timestamps to ATM IV values")
    seeded = []
    for stamp, value in iv_history.items():
        moment = pd.Timestamp(stamp)
        if pd.isna(moment):
            raise ValueError("IV history requires valid observation timestamps")
        period = moment.to_pydatetime() if sampling == "bar" else moment.date()
        iv = _iv(value)
        seeded.append((period, round(iv, _iv_decimals(handler, moment) + 1)))
    seeded.sort(key=lambda sample: sample[0])
    periods = [period for period, _ in seeded]
    if len(set(periods)) < len(periods):
        raise ValueError("IV history contains duplicate sampling periods")
    return [iv for _, iv in seeded], periods[-1] if periods else None


def _strike_table(snapshot, parse, root, expiry_day):
    table = {}
    for symbol, payload in snapshot.items():
        contract = parse(str(symbol))
        if contract is not None and contract[0] == root and contract[1] == expiry_day:
            table.setdefault(contract[2], {})[contract[3]] = payload
    return table


def _nearest(table, spot):
    if table and np.isfinite(spot) and spot > 0:
        strike = min(table, key=lambda value: (abs(value - spot), value))
        return strike, table[strike]
    return np.nan, {}


def _paired_iv(pair, decimals):
    call, put = (round(_iv(pair.get(side, {}).get("iv")), decimals) for side in SIDES)
    return round((call + put) / 2, decimals + 1)


def _rank(history, current, length):
    values = np.fromiter(history, dtype=float, count=len(history))
    observed = int(np.isfinite(values).sum())
    if len(values) < length or observed < length or not np.isfinite(current):
        return np.nan, observed
    below = np.count_nonzero(values < current)
    return float(below / length * 100), observed


class MetricState:
    __slots__ = ("config", "history", "seed_end", "last", "pending", "timestamp", "result")

    def __init__(self, config, history, seed_end):
        self.config = config
        self.history = history
        self.seed_end = seed_end
        self.last = None
        self.pending = None
        self.timestamp = None
        self.result = None

    def carried(self, expiry_day):
        if self.last is None or self.last[3] != expiry_day:
            return NO_IV
        return self.last[:3]

    def rolled(self, period):
        history = deque(self.history, maxlen=self.history.maxlen)
        if self.pending is not None and self.pending[0] != period:
            history.append(self.pending[1])
        return history


class SymbolOptionMetrics:
    def __init__(self, handler):
        self.handler = handler
        self.states = {}
        self.timestamp = None
        self.snapshot = None
        self.snapshot_names = None

    def register(
        self,
        name,
        expiry_type="monthly",
        expiry_number=0,
        ivp_length=252,
        sampling="daily",
        strike_min=None,
        strike_max=None,
        iv_history=None,
    ):
        if not isinstance(name, str) or not name:
            raise ValueError("Option metrics name must be non-empty")
        ivp_length = validate_length(ivp_length)
        if sampling not in SAMPLINGS:
            raise ValueError("sampling must be 'daily' or 'bar'")
        if expiry_type not in getattr(self.handler, "_metrics_expiry_types", ("monthly", "weekly")):
            raise ValueError("expiry_type must be 'monthly' or 'weekly'")
        if isinstance(expiry_number, bool) or not isinstance(expiry_number, int) or expiry_number < 0:
            raise ValueError("expiry_number must be a non-negative integer")
        _root(self.handler.symbolName)
        _strike_range(strike_min, strike_max)
        config = (expiry_type, expiry_number, ivp_length, sampling, strike_min, strike_max)
        if name in self.states:
            if self.states[name].config != config:
                raise ValueError("Use a new metrics name when changing its IV history definition")
            return
        seeded, seed_end = (
            ([], None) if iv_history is None else _seed_history(iv_history, sampling, self.handler)
        )
        self.states[name] = MetricState(config, deque(seeded, maxlen=ivp_length), seed_end)

    def _universe(self, timestamp):
        import pandas as pd

        narrow = getattr(self.handler, "option_universe", None)
        if narrow is not None:
            wanted = []
            for state in self.states.values():
                kind, number = state.config[:2]
                expiry = self.handler.getExpiry(expType=kind, expNo=number)
                if not _no_expiry(expiry):
                    wanted.append(pd.Timestamp(expiry).date())
            found = narrow(timestamp, wanted)
            if found is not None:
                return found
        return self.handler.getMultiData(ts=timestamp) or {}

    def _spot(self, timestamp, expiry):
        handler = self.handler
        fallback = handler.underlyingName
        symbol = getattr(handler, "_metrics_underlying_name", fallback)
        reference = getattr(handler, "_metrics_reference_symbol", None)
        if reference is not None:
            symbol = reference(expiry)
        if symbol not in self.snapshot and getattr(handler, "kind", None) == "mcx":
            extra = handler._snapshot(timestamp, [symbol], exact=True)
            if symbol in extra:
                self.snapshot = {**self.snapshot, symbol: extra[symbol]}
        close = (self.snapshot.get(symbol) or {}).get("close", np.nan)
        return symbol, np.nan if close is None else float(close)

    def _record(self, state, timestamp):
        import pandas as pd

        handler = self.handler
        kind, number, length, sampling, strike_min, strike_max = state.config
        period = timestamp if sampling == "bar" else timestamp.date()
        if state.seed_end is not None and period <= state.seed_end:
            raise ValueError("Seed IV history must precede the first sampling period the strategy reads")
        expiry = handler.getExpiry(expType=kind, expNo=number)
        if _no_expiry(expiry):
            raise LookupError("No expiry available for symbol option metrics")
        root = handler.symbolName
        ratio = getattr(handler, "_metrics_pcr", pcr)
        oi, volume = (
            ratio(self.snapshot, root, expiry, field, strike_min, strike_max) for field in PCR_FIELDS
        )
        underlying_symbol, spot = self._spot(timestamp, expiry)
        expiry_key = getattr(handler, "_metrics_expiry_key", None)
        expiry_day = pd.Timestamp(expiry).date() if expiry_key is None else expiry_key(expiry)
        parse = getattr(handler, "_metrics_parse_contract", option_contract)
        atm_strike, pair = _nearest(_strike_table(self.snapshot, parse, root, expiry_day), spot)
        raw_iv = _paired_iv(pair, _iv_decimals(handler, timestamp))
        fresh = bool(np.isfinite(raw_iv))
        iv, iv_timestamp, iv_strike = (raw_iv, timestamp, atm_strike) if fresh else state.carried(expiry_day)
        history = state.rolled(period)
        ivp, observed = _rank(history, iv, length)
        state.result = {
            "symbol": root,
            "underlying_symbol": underlying_symbol,
            "timestamp": timestamp,
            "expiry": expiry_day,
            "atm_strike": atm_strike,
            "iv": iv,
            "ivp": ivp,
            "raw_iv": raw_iv,
            "iv_is_carried": bool(np.isfinite(iv)) and not fresh,
            "iv_timestamp": iv_timestamp,
            "iv_strike": iv_strike,
            "ivp_observations": observed,
            "ivp_sampling": sampling,
            "pcr_oi": oi["PCR"],
            "pcr_volume": volume["PCR"],
            "put_oi": oi["put_total"],
            "call_oi": oi["call_total"],
            "put_volume": volume["put_total"],
            "call_volume": volume["call_total"],
            "put_contracts": oi["put_contracts"],
            "call_contracts": oi["call_contracts"],
            "missing_oi_contracts": oi["missing_contracts"],
            "missing_volume_contracts": volume["missing_contracts"],
        }
        state.history = history
        state.pending = (period, iv)
        state.last = (iv, iv_timestamp, iv_strike, expiry_day)
        state.timestamp = timestamp

    def update(self, timestamp):
        if self.timestamp is not None and timestamp < self.timestamp:
            raise ValueError("Symbol option metrics cannot consume timestamps out of order")
        names = set(self.states)
        if timestamp != self.timestamp or names != self.snapshot_names:
            self.snapshot = self._universe(timestamp)
            self.snapshot_names = names
        for state in self.states.values():
            if state.timestamp != timestamp:
                self._record(state, timestamp)
        self.timestamp = timestamp

    def read(self, name, timestamp):
        self.update(timestamp)
        return dict(self.states[name].result)
