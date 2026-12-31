from __future__ import annotations

import re
from contextlib import contextmanager, nullcontext
from functools import wraps

from strategy.sdk.base.strategy import Strategy
from strategy.sdk.base.support import STOCK_ALIASES
from strategy.sdk.legs.leg import LegHandler

INDEX_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "BANKEX")
SYMBOL_SUFFIX = re.compile(r"-(?:I|II|III)|\d{2}[A-Z]{3}\d{2}(?:FUT|\d+(?:\.\d+)?(?:CE|PE))|_ATM_\d{8}")
KIND_NAMES = {"index": "index options", "mcx": "MCX commodities", "stock": "stock F&O"}
NO_DELTA = (
    "There is no MultiStrategy for Delta Exchange: run one strategy per underlying (BTC or ETH)."
)


class MultiSymbolError(ValueError):
    pass


def check_underlyings(handlers):
    if not handlers:
        raise MultiSymbolError("A MultiStrategy needs at least one underlying in symbols.")
    kinds = {}
    for symbol, handler in handlers.items():
        kind = getattr(handler, "kind", None) or "index"
        if kind == "delta":
            raise MultiSymbolError(NO_DELTA)
        kinds.setdefault(kind, []).append(symbol)
    if len(kinds) > 1:
        groups = "; ".join(
            f"{KIND_NAMES.get(kind, kind)}: {', '.join(names)}" for kind, names in kinds.items()
        )
        raise MultiSymbolError(
            "A MultiStrategy trades underlyings of one kind "
            f"(index options, MCX commodities or stock F&O). Got {groups}."
        )
    if "index" in kinds:
        unsupported = [name for name in kinds["index"] if name not in INDEX_SYMBOLS]
        if unsupported:
            raise MultiSymbolError(
                f"Index MultiStrategy symbols must be from {', '.join(INDEX_SYMBOLS)}; "
                f"got {', '.join(unsupported)}."
            )
    return next(iter(kinds))


def _in_symbol_scope(fn):
    @wraps(fn)
    def wrapper(self, *args, **kwargs):
        underlying = self.__dict__.get("underlying")
        if underlying is None:
            return fn(self, *args, **kwargs)
        with self._strategy._symbol_scope(underlying):
            return fn(self, *args, **kwargs)

    return wrapper


SKIPPED_LEG_NAMES = {"__init__", "__new__", "__getattr__", "__getattribute__", "__setattr__", "__dir__"}


class MultiLegHandler(LegHandler):
    pass


for _name, _value in list(vars(LegHandler).items()):
    if _name in SKIPPED_LEG_NAMES or (_name.startswith("__") and _name.endswith("__")):
        continue
    if isinstance(_value, (classmethod, staticmethod)):
        continue
    if isinstance(_value, property):
        wrapped = property(
            _in_symbol_scope(_value.fget) if _value.fget else None,
            _in_symbol_scope(_value.fset) if _value.fset else None,
            _value.fdel,
            _value.__doc__,
        )
        setattr(MultiLegHandler, _name, wrapped)
    elif callable(_value):
        setattr(MultiLegHandler, _name, _in_symbol_scope(_value))
del _name, _value


class _SymbolBoundList(list):
    def __init__(self, strategy, iterable=()):
        self._strategy = strategy
        super().__init__()
        for item in iterable:
            self.append(item)

    def append(self, item):
        super().append(self._strategy._bind_to_active_symbol(item))


class _SymbolBoundDict(dict):
    def __init__(self, strategy, mapping=None):
        self._strategy = strategy
        super().__init__()
        for key, value in (mapping or {}).items():
            self[key] = value

    def __setitem__(self, key, value):
        super().__setitem__(key, self._strategy._bind_to_active_symbol(value))


class MultiStrategy(Strategy):
    leg_handler_class = MultiLegHandler
    symbol_aliases = STOCK_ALIASES

    @property
    def _data(self):
        data_map = self.__dict__.get("_multi_data")
        if not data_map:
            raise RuntimeError("MultiStrategy data handlers not initialized")
        return data_map[self.__dict__["_multi_stack"][-1]]

    @_data.setter
    def _data(self, value):
        if isinstance(value, dict):
            data_map = {str(k).upper(): v for k, v in value.items()}
        else:
            data_map = {str(value.symbolName).upper(): value}
        check_underlyings(data_map)
        self.__dict__["_multi_data"] = data_map
        self.__dict__["_multi_primary"] = next(iter(data_map))
        self.__dict__["_multi_stack"] = [self.__dict__["_multi_primary"]]

    @property
    def _activeSymbol(self):
        return self.__dict__["_multi_stack"][-1]

    @property
    def primarySymbol(self):
        return self.__dict__["_multi_primary"]

    @property
    def underlyings(self):
        return list(self.__dict__["_multi_data"])

    @property
    def _handlers(self):
        return self.__dict__["_multi_data"]

    def _canonical_public_symbol(self, symbol):
        value = str(symbol).strip().upper()
        names = self.__dict__.get("_multi_data") or {}
        for alias, root in self.symbol_aliases.items():
            if value.startswith(alias) and root in names and not value.startswith(root):
                value = root + value[len(alias) :]
                break
        return value

    @contextmanager
    def use(self, symbol):
        symbol = self._canonical_public_symbol(symbol)
        if symbol not in self._handlers:
            raise ValueError(f"Unknown underlying '{symbol}'. Available: {self.underlyings}")
        stack = self.__dict__["_multi_stack"]
        stack.append(symbol)
        try:
            yield self
        finally:
            stack.pop()

    def _symbol_scope(self, underlying):
        if underlying is None:
            return nullcontext()
        return self.use(underlying)

    def _check_underlying(self, underlying):
        if underlying is not None and self._canonical_public_symbol(underlying) not in self._handlers:
            raise ValueError(f"Unknown underlying '{underlying}'. Available: {self.underlyings}")

    def _bind_to_active_symbol(self, item):
        if not callable(item):
            return item
        symbol = self._activeSymbol

        def bound(*args, _fn=item, _symbol=symbol, **kwargs):
            with self.use(_symbol):
                return _fn(*args, **kwargs)

        return bound

    @property
    def _triggers(self):
        return self.__dict__.get("_multi_triggers", [])

    @_triggers.setter
    def _triggers(self, value):
        self.__dict__["_multi_triggers"] = _SymbolBoundList(self, value)

    @property
    def attrNames(self):
        return self.__dict__.get("_multi_attr_names", {})

    @attrNames.setter
    def attrNames(self, value):
        self.__dict__["_multi_attr_names"] = _SymbolBoundDict(self, value)

    def _root_for(self, symbol=None, underlying=None):
        root = self._canonical_public_symbol(underlying) if underlying else self._activeSymbol
        if root not in self._handlers:
            raise ValueError(f"Unknown underlying {root!r}; available: {self.underlyings}")
        if symbol is None:
            return root
        symbol = self._canonical_public_symbol(symbol)
        for candidate in sorted(self.underlyings, key=len, reverse=True):
            if not symbol.startswith(candidate):
                continue
            suffix = symbol[len(candidate) :]
            if not suffix or SYMBOL_SUFFIX.fullmatch(suffix):
                if underlying and candidate != root:
                    raise ValueError(f"Symbol {symbol!r} does not belong to {root!r}")
                return candidate
        if self._handlers[root].kind != "index":
            raise ValueError(f"Unknown market symbol {symbol!r}; use a full symbol from {self.underlyings}")
        return root

    @contextmanager
    def _market_scope(self, symbol=None, underlying=None):
        with self.use(self._root_for(symbol, underlying)):
            yield None if symbol is None else self._canonical_public_symbol(symbol)

    def _root_of_key(self, key):
        if not key:
            return None
        for root, handler in self._handlers.items():
            if getattr(handler, "underlying_key", None) == key:
                return root
        return None

    def _root_of_snapshot(self, snapshot):
        root = self._root_of_key((snapshot or {}).get("underlying"))
        if root is not None:
            return root
        symbol = (snapshot or {}).get("symbol")
        if symbol:
            try:
                return self._root_for(symbol)
            except ValueError:
                pass
        return self.primarySymbol

    def runNewDay(self):
        active = self._activeSymbol
        for root, handler in self._handlers.items():
            if root == active:
                continue
            day = handler._currentDay
            handler.set_strikeDiff(day)
            handler.set_expiries(day)
            handler.set_currentTradingDays(day)
            handler.load_day(day)
            handler.set_currentTimestamps(day)
        super().runNewDay()

    def _receive(self, snapshot, leg=None, rebuild=True):
        if not snapshot or not snapshot.get("uid"):
            return
        root = self._root_of_snapshot(snapshot)
        with self.use(root):
            super()._receive(snapshot, leg=leg, rebuild=rebuild)
        mirror = self._Legs.get(snapshot.get("leg_id"))
        if mirror is not None and mirror.__dict__.get("underlying") is None:
            mirror.underlying = root

    def _position_row(self, snapshot):
        uid = snapshot["uid"]
        if uid in self._position_rows:
            return self._position_rows[uid]
        root = self._root_of_snapshot(snapshot)
        with self.use(root):
            row = super()._position_row(snapshot)
        row["underlying"] = root
        return row

    def _trade_row(self, snapshot, row, lots, qty, entry, price, remark, moment):
        root = row.get("underlying") or self._root_of_snapshot(snapshot)
        with self.use(root):
            trade = super()._trade_row(snapshot, row, lots, qty, entry, price, remark, moment)
        trade["underlying"] = root
        return trade

    def _close_price(self, symbol):
        try:
            root = self._root_for(symbol)
        except ValueError:
            root = self._activeSymbol
        with self.use(root):
            return super()._close_price(symbol)

    def _sync_position_extremes(self, symbol=None):
        rows = self.position
        groups = {}
        for row in rows:
            groups.setdefault(row.get("underlying") or self.primarySymbol, []).append(row)
        try:
            for root, group in groups.items():
                self.position = group
                with self.use(root):
                    super()._sync_position_extremes(symbol=symbol)
        finally:
            self.position = rows

    @property
    def mtm(self):
        booked = sum(trade["pnl"] for trade in self.intradayTrades)
        open_pnl = []
        for pos in self.position:
            try:
                with self.use(pos.get("underlying") or self.primarySymbol):
                    data = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)
                if data and "close" in data:
                    price = data["close"]
                    open_pnl.append(
                        (pos["entryPrice"] - price) * pos["qty"]
                        if pos["transactionType"] == "sell"
                        else (price - pos["entryPrice"]) * pos["qty"]
                    )
            except Exception:
                continue
        return booked + sum(open_pnl)

    @property
    def open_mtm(self):
        open_pnl = []
        for pos in self.position:
            with self.use(pos.get("underlying") or self.primarySymbol):
                price = self._data.getTimestampData(symbol=pos["symbol"], timeframe=1)["close"]
            open_pnl.append(
                (pos["entryPrice"] - price) * pos["qty"]
                if pos["transactionType"] == "sell"
                else (price - pos["entryPrice"]) * pos["qty"]
            )
        return sum(open_pnl)

    def addLeg(self, *args, underlying=None, **kwargs):
        root = self._root_for(kwargs.get("symbol"), underlying)
        if self._handlers[root].kind != "index":
            previous = self._Legs.get(kwargs.get("legID"))
            if previous is not None:
                kwargs.setdefault("segment", previous.segment)
            kwargs.setdefault("expiry", {"expType": "monthly", "expNo": 0})
        if kwargs.get("symbol"):
            kwargs["symbol"] = self._canonical_public_symbol(kwargs["symbol"])
        with self.use(root):
            return super().addLeg(*args, underlying=root, **kwargs)

    def placeOrder(
        self,
        symbol,
        transactionType,
        qty,
        lots=None,
        *args,
        price=None,
        remark="",
        tag="",
        candle="current",
        tf=None,
        multiplier=None,
        underlying=None,
    ):
        with self._market_scope(symbol, underlying) as symbol:
            return super().placeOrder(
                symbol,
                transactionType,
                qty,
                lots,
                *args,
                price=price,
                remark=remark,
                tag=tag,
                candle=candle,
                tf=tf,
                multiplier=multiplier,
            )

    def getATM(self, candlePosition="current", strikeDiff=None, asof=None, underlying=None):
        with self._symbol_scope(underlying):
            return super().getATM(candlePosition=candlePosition, strikeDiff=strikeDiff, asof=asof)

    def getExpiry(self, expType="monthly", expNo=None, underlying=None):
        with self._symbol_scope(underlying):
            if expNo is None and self._kind != "index":
                expNo = 0
            return super().getExpiry(expType=expType, expNo=expNo)

    def calculateDTE(self, expType="monthly", expNo=0, underlying=None):
        with self._symbol_scope(underlying):
            return super().calculateDTE(expType=expType, expNo=expNo)

    def calculateCalendarDTE(self, expType="monthly", expNo=0, underlying=None):
        with self._symbol_scope(underlying):
            return super().calculateCalendarDTE(expType=expType, expNo=expNo)

    def lotSize(self, underlying=None):
        with self._symbol_scope(underlying):
            return self.getLotSize

    def getCandleData(self, symbol, *args, underlying=None, **kwargs):
        with self._market_scope(symbol, underlying) as symbol:
            return super().getCandleData(symbol, *args, **kwargs)

    def getTimestampData(self, symbol=None, *args, underlying=None, **kwargs):
        with self._market_scope(symbol, underlying) as symbol:
            return super().getTimestampData(symbol, *args, **kwargs)

    def getCurrentData(self, symbol=None, position=None, underlying=None):
        with self._market_scope(symbol, underlying) as symbol:
            return super().getCurrentData(symbol, position)

    def getMultiData(self, symbols=None, position=None, ts=None, underlying=None):
        if isinstance(symbols, str):
            symbols = [symbols] if symbols else []
        if not symbols:
            with self._market_scope(underlying=underlying):
                return super().getMultiData(symbols=[], position=position, ts=ts)
        groups = {}
        for symbol in symbols:
            groups.setdefault(self._root_for(symbol, underlying), []).append(
                self._canonical_public_symbol(symbol)
            )
        result = {}
        for root, group in groups.items():
            with self.use(root):
                found = super().getMultiData(symbols=group, position=position, ts=ts)
            if found:
                result.update(found)
        return result

    def register_candle_data(self, *args, underlying=None, **kwargs):
        with self._market_scope(kwargs.get("symbol"), underlying):
            return super().register_candle_data(*args, **kwargs)

    def getCandleDataSym(self, *args, underlying=None, **kwargs):
        with self._market_scope(kwargs.get("symbol"), underlying):
            return super().getCandleDataSym(*args, **kwargs)

    def next_quarterly_results(self, known_only=True, underlying=None):
        with self._symbol_scope(underlying):
            return super().next_quarterly_results(known_only=known_only)

    def last_quarterly_results(self, underlying=None):
        with self._symbol_scope(underlying):
            return super().last_quarterly_results()

    def days_to_quarterly_results(self, kind="trading", known_only=True, underlying=None):
        with self._symbol_scope(underlying):
            return super().days_to_quarterly_results(kind=kind, known_only=known_only)

    def days_since_quarterly_results(self, kind="trading", underlying=None):
        with self._symbol_scope(underlying):
            return super().days_since_quarterly_results(kind=kind)


class DataGroup:
    def __init__(self, handlers):
        self.handlers = dict(handlers)
        self.primary = next(iter(self.handlers.values()))

    def __getattr__(self, name):
        if name in ("handlers", "primary"):
            raise AttributeError(name)
        return getattr(self.primary, name)

    @property
    def others(self):
        return [handler for handler in self.handlers.values() if handler is not self.primary]

    def set_day(self, day):
        for handler in self.handlers.values():
            handler.set_day(day)

    def set_clock(self, candle):
        for handler in self.handlers.values():
            handler.set_clock(candle)

    def forget_today(self):
        for handler in self.handlers.values():
            forget = getattr(handler, "forget_today", None)
            if callable(forget):
                forget()

    def set_calendar(self, calendar):
        for handler in self.handlers.values():
            setter = getattr(handler, "set_calendar", None)
            if callable(setter):
                setter(calendar)
            else:
                handler.calendar = calendar


def is_multi(cls):
    return isinstance(cls, type) and issubclass(cls, MultiStrategy)


__all__ = [
    "INDEX_SYMBOLS",
    "STOCK_ALIASES",
    "DataGroup",
    "MultiLegHandler",
    "MultiStrategy",
    "MultiSymbolError",
    "check_underlyings",
    "is_multi",
]
