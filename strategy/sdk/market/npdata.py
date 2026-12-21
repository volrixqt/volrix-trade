from bisect import bisect_left, bisect_right
from collections.abc import Hashable

import numpy as np

_SEARCH = {"left": bisect_left, "right": bisect_right}


def later_than(value, limit):
    try:
        return value > limit
    except TypeError:
        pass
    try:
        return np.datetime64(value, "us") > np.datetime64(limit, "us")
    except (TypeError, ValueError):
        return False


def _micros(value):
    if isinstance(value, (int, np.integer)):
        return int(value)
    if not isinstance(value, Hashable):
        raise TypeError(f"unhashable type: '{type(value).__name__}'")
    moment = (
        value.astype("datetime64[us]") if isinstance(value, np.datetime64) else np.datetime64(value, "us")
    )
    return int(moment.view("i8"))


def _pick(columns, name, error):
    if name not in columns:
        raise error(name)
    return columns[name]


class NPYView:
    def __init__(self, data, start_idx=None, end_idx=None):
        self._source = data
        self._start = start_idx or 0
        self._end = data._live_end if end_idx is None else end_idx

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _pick(self._source._columns, name, AttributeError)[self._start : self._end]

    def __getitem__(self, name):
        return _pick(self._source._columns, name, KeyError)[self._start : self._end]

    def __contains__(self, name):
        return name in self._source._columns

    def keys(self):
        return self._source._columns.keys()

    def __len__(self):
        return self._end - self._start

    def get(self, start=None, end=None):
        source = self._source
        visible = source._visible_end()
        first = source._resolve_bound(start, "left", 0)
        last = source._resolve_bound(end, "right", source._live_end if visible is None else visible)
        if visible is not None:
            last = min(last, visible)
        last = min(last, self._end)
        return NPYView(source, first, max(first, last))

    def _up_to_now(self):
        visible = self._source._visible_end()
        if visible is None or self._end <= visible:
            return self
        return NPYView(self._source, min(self._start, visible), visible)

    def tail(self, count, end=None):
        if count is None:
            return self
        if count <= 0:
            return NPYView(self._source, self._end, self._end)
        last = min(self._source._resolve_bound(end, "right", self._end), self._end)
        return NPYView(self._source, max(self._start, last - int(count)), last)

    def to_polars(self, start=None, end=None):
        import polars as pl

        view = self if start is None and end is None else self.get(start=start, end=end)
        return pl.DataFrame({name: view[name] for name in view.keys()})


def _frozen(values):
    values = np.asarray(values)
    if values.flags.writeable:
        if not values.flags.owndata:
            values = values.copy()
        values.flags.writeable = False
    return values.view() if values.flags.owndata else values


def _columns(df):
    if isinstance(df, dict):
        return {name: _frozen(values) for name, values in df.items()}
    return {name: _frozen(df[name].to_numpy()) for name in df.columns}


class NPYData(NPYView):
    def __init__(self, df):
        self._columns = _columns(df)
        self._dt = self._columns["datetime"].astype("datetime64[us]")
        self._clock = None
        self._live_timestamp = None
        self._live_end = 0
        super().__init__(self, 0, 0)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _pick(self._columns, name, AttributeError)

    def __getitem__(self, name):
        return _pick(self._columns, name, KeyError)

    def __len__(self):
        return len(self._dt)

    def _resolve_bound(self, value, side, default):
        if value is None:
            return default
        if value == self._live_timestamp and side == "right":
            return self._live_end
        return _SEARCH[side](memoryview(self._dt.view("i8")), _micros(value))

    def _visible_end(self):
        now = None if self._clock is None else self._clock()
        return None if now is None else self._resolve_bound(now, "right", len(self._dt))

    def update_timestamp(self, timestamp):
        if timestamp == self._live_timestamp:
            return
        self._live_end = self._resolve_bound(timestamp, "right", self._live_end)
        self._live_timestamp = timestamp

    def get(self, start=None, end=None):
        visible = self._visible_end()
        first = self._resolve_bound(start, "left", 0)
        last = self._resolve_bound(end, "right", len(self._dt) if visible is None else visible)
        if visible is not None:
            last = min(last, visible)
        return NPYView(self, first, max(first, last))

    def tail(self, count, end=None):
        if count is None:
            return self
        visible = self._visible_end()
        if count <= 0:
            stop = self._live_end if visible is None else min(self._live_end, visible)
            return NPYView(self, stop, stop)
        last = self._live_end if end is None else self._resolve_bound(end, "right", 0)
        if visible is not None:
            last = min(last, visible)
        return NPYView(self, max(0, last - int(count)), last)

    def to_polars(self, start=None, end=None):
        return self.get(start=start, end=end).to_polars()

    def is_empty(self):
        return len(self._dt) == 0
