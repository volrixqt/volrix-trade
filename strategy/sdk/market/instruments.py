from __future__ import annotations

import difflib
import json
import threading
from bisect import bisect_left
from collections import Counter, OrderedDict
from datetime import date
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

from core.catalog.instrument_catalog import (
    CASH_SEGMENTS,
    FO_SEGMENTS,
    KINDS,
    UNDERLYING_SEGMENTS,
    Catalog,
    CatalogCache,
    Chain,
    ChainRow,
    ExpiryInfo,
    Invalid,
    NotFound,
    Underlying,
    _strike_text,
    parse_strike,
)
from core.catalog.instruments import INSTRUMENT_COLUMNS, INSTRUMENTS_FILE, SEGMENTS, Instrument, current_dir
from core.catalog.lots import lot_value

if TYPE_CHECKING:
    import polars as pl

COLUMNS = list(INSTRUMENT_COLUMNS)
ORDER = ["segment", "name", "expiry", "strike", "instrument_type"]
SPOT_SEGMENTS = ("NSE_EQ", "BSE_EQ", "NSE_INDEX", "BSE_INDEX")
SYMBOL_SEGMENTS = CASH_SEGMENTS + ("NSE_INDEX", "BSE_INDEX", "MCX_INDEX")
DERIVATIVE_TYPES = ("FUT", "CE", "PE")
INDEX_SNAPSHOT_SPOTS = ("INDIAVIX", "GOLDBEES", "SILVERBEES", "NIFTYBEES", "BANKBEES", "MON100")
STOCK_SNAPSHOT_SPOTS = ("INDIAVIX",)
CONTINUOUS_SUFFIXES = ("-I", "-II", "-III")
QUERIES = ("name", "names", "derivative_names", "symbol", "key")
ANSWER_TIMEOUT = 30.0
MAX_LOOKUP = 256


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _first_by_name(rows: list[Instrument]) -> list[Instrument]:
    if not rows:
        return []
    name = rows[0].name
    return [row for row in rows if row.name == name]


def _cash_order(row: Instrument) -> tuple:
    return (row.segment, row.name, 0 if row.series == "EQ" else 1, row.key)


class SymbolNotFound(NotFound):
    def __init__(self, reader: InstrumentReader, symbol: str, wanted: str, segment: str):
        LookupError.__init__(self, symbol, segment)
        self._reader = reader
        self._parts = (symbol, wanted, segment)
        self._message: str | None = None

    @property
    def message(self) -> str:
        if self._message is None:
            self._message = self._reader.symbol_hint(*self._parts)
        return self._message

    def __str__(self) -> str:
        return self.message


class InstrumentReader:
    brokers: tuple[str, ...] = ()

    pick_expiry = Catalog.pick_expiry
    _fo = Catalog._fo
    _merge = staticmethod(Catalog._merge)

    def __init__(self, folder: Path | str, names: int = 32, keys: int = 4096):
        self.folder = Path(folder)
        self.day = date.fromisoformat(self.folder.name)
        self.path = self.folder / INSTRUMENTS_FILE
        self.signature = _signature(self.path)
        self._names_kept = max(1, names)
        self._keys_kept = max(1, keys)
        self._lock = threading.RLock()
        self._rows: OrderedDict[str, list[Instrument]] = OrderedDict()
        self._items: dict[str, dict[str, Underlying]] = {}
        self._keys: OrderedDict[str, Instrument | None] = OrderedDict()
        self._symbols: OrderedDict[str, dict[str, Instrument]] = OrderedDict()
        self._segment_names: dict[str, list[str]] = {}

    def _scan(self, predicate: pl.Expr, columns: list[str] | None = None) -> pl.DataFrame:
        import polars as pl

        return pl.scan_parquet(self.path).select(columns or COLUMNS).filter(predicate).collect()

    def _instruments(self, frame: pl.DataFrame) -> list[Instrument]:
        rows = [Instrument(*row) for row in frame.select(COLUMNS).iter_rows()]
        for row in rows:
            if row.lot_size is not None:
                row.lot_size = lot_value(row.segment, row.name, row.lot_size)
        return rows

    def query(self, kind: str, value: str) -> list:
        if kind == "name":
            return self._name_query(value)
        if kind == "names":
            return self._names_query(value, False)
        if kind == "derivative_names":
            return self._names_query(value, True)
        if kind == "symbol":
            return self._symbol_query(value)
        if kind == "key":
            return self._key_query(value)
        raise ValueError(f"Unknown instrument query {kind!r}.")

    def _name_query(self, wanted: str) -> list[Instrument]:
        import polars as pl

        frame = self._scan(pl.col("name").str.to_uppercase() == wanted).sort(ORDER, nulls_last=False)
        return self._instruments(frame)

    def _names_query(self, segment: str, derivatives: bool) -> list[str]:
        import polars as pl

        predicate = pl.col("segment") == segment
        if derivatives:
            predicate = (
                predicate & pl.col("expiry").is_not_null() & pl.col("instrument_type").is_in(DERIVATIVE_TYPES)
            )
        frame = self._scan(predicate, ["segment", "name", "expiry", "instrument_type"])
        return sorted(set(frame["name"].to_list()))

    def _symbol_query(self, wanted: str) -> list[Instrument]:
        import polars as pl

        name = pl.col("name").str.to_uppercase()
        frame = (
            self._scan(
                pl.col("segment").is_in(SYMBOL_SEGMENTS)
                & (
                    (name == wanted)
                    | (pl.col("symbol").str.to_uppercase() == wanted)
                    | (pl.col("display_name").str.to_uppercase() == wanted)
                )
            )
            .with_columns(
                (name != wanted).alias("_name_rank"),
                (pl.col("series") != "EQ").fill_null(True).alias("_series_rank"),
            )
            .sort(["segment", "_name_rank", "_series_rank", "key"])
        )
        return self._instruments(frame)

    def _key_query(self, key: str) -> list[Instrument]:
        import polars as pl

        return self._instruments(self._scan(pl.col("key") == key))

    def _name_rows(self, wanted: str) -> list[Instrument]:
        with self._lock:
            rows = self._rows.get(wanted)
            if rows is not None:
                self._rows.move_to_end(wanted)
                return rows
            rows = self._name_query(wanted)
            self._rows[wanted] = rows
            self._items.pop(wanted, None)
            while len(self._rows) > self._names_kept:
                old, _ = self._rows.popitem(last=False)
                self._items.pop(old, None)
            return rows

    def _underlyings(self, wanted: str) -> dict[str, Underlying]:
        with self._lock:
            rows = self._name_rows(wanted)
            items = self._items.get(wanted)
            if items is None:
                items = self._items[wanted] = self._build(rows)
            return items

    def _build(self, rows: list[Instrument]) -> dict[str, Underlying]:
        spot: dict[tuple[str, str], str] = {}
        cash = sorted((r for r in rows if r.segment in SPOT_SEGMENTS), key=_cash_order)
        for row in cash:
            spot.setdefault((row.segment, row.name.upper()), row.key)
        items: dict[str, Underlying] = {}
        for segment in FO_SEGMENTS:
            contracts = _first_by_name(
                [
                    r
                    for r in rows
                    if r.segment == segment and r.expiry is not None and r.instrument_type in DERIVATIVE_TYPES
                ]
            )
            if contracts:
                items[segment] = self._derivative_item(segment, contracts, spot)
        for segment in CASH_SEGMENTS:
            listed = [r for r in cash if r.segment == segment]
            if listed:
                first = listed[0]
                items[segment] = Underlying(
                    name=first.name,
                    segment=segment,
                    exchange=SEGMENTS[segment],
                    types=("EQ",),
                    lot_size=1,
                    nearest_expiry=None,
                    expiry_count=0,
                    key=first.key,
                    underlying_key=first.key,
                )
        return items

    def _derivative_item(
        self, segment: str, contracts: list[Instrument], spot: dict[tuple[str, str], str]
    ) -> Underlying:
        name = contracts[0].name
        exchange = SEGMENTS[segment]
        grouped: dict[str, dict[date, tuple[set, list]]] = {}
        limits: dict[str, dict[date, tuple[list, list]]] = {}
        types: set[str] = set()
        for row in contracts:
            kind = "FUT" if row.instrument_type == "FUT" else "OPT"
            strikes, lots = grouped.setdefault(kind, {}).setdefault(row.expiry, (set(), []))
            freezes, max_qtys = limits.setdefault(kind, {}).setdefault(row.expiry, ([], []))
            if row.strike is not None:
                strikes.add(row.strike)
            if row.lot_size is not None:
                lots.append(row.lot_size)
            if row.freeze_qty is not None:
                freezes.append(row.freeze_qty)
            if row.max_order_qty is not None:
                max_qtys.append(row.max_order_qty)
            types.add(row.instrument_type)
        futures = set(grouped.get("FUT", {}))
        options = set(grouped.get("OPT", {}))
        infos: dict[str, list[ExpiryInfo]] = {}
        for kind in KINDS:
            per_expiry = grouped.get(kind)
            if not per_expiry:
                continue
            last_of_month: dict[tuple[int, int], date] = {}
            for expiry in sorted(per_expiry):
                last_of_month[(expiry.year, expiry.month)] = expiry
            infos[kind] = [
                ExpiryInfo(
                    expiry=expiry,
                    days_to_expiry=(expiry - self.day).days,
                    monthly=last_of_month[(expiry.year, expiry.month)] == expiry,
                    options=expiry in options,
                    futures=expiry in futures,
                    strike_count=len(per_expiry[expiry][0]) if kind == "OPT" else 0,
                    lot_size=min(per_expiry[expiry][1]) if per_expiry[expiry][1] else None,
                    freeze_qty=min(limits[kind][expiry][0], default=None),
                    max_order_qty=min(limits[kind][expiry][1], default=None),
                )
                for expiry in sorted(per_expiry)
            ]
        merged = self._merge(infos)
        nearest = merged[0] if merged else None
        underlying_key = None
        if segment != "MCX_FO":
            underlying_key = spot.get((f"{exchange}_INDEX", name.upper())) or spot.get(
                (f"{exchange}_EQ", name.upper())
            )
        freeze, max_qty = None, None
        for kind in ("OPT", "FUT"):
            if kind in limits:
                freezes, max_qtys = limits[kind][min(limits[kind])]
                freeze, max_qty = min(freezes, default=None), min(max_qtys, default=None)
                break
        return Underlying(
            name=name,
            segment=segment,
            exchange=exchange,
            types=tuple(t for t in DERIVATIVE_TYPES if t in types),
            lot_size=nearest.lot_size if nearest else None,
            nearest_expiry=nearest.expiry if nearest else None,
            expiry_count=len(merged),
            underlying_key=underlying_key,
            freeze_qty=freeze,
            max_order_qty=max_qty,
            expiries=infos,
        )

    def _names_in(self, segment: str) -> list[str]:
        with self._lock:
            names = self._segment_names.get(segment)
            if names is None:
                names = self._names_query(segment, segment in FO_SEGMENTS)
                self._segment_names[segment] = names
            return names

    def underlying(self, name: str, segment: str | None = None, *, cash: bool = False) -> Underlying:
        wanted = (name or "").strip().upper()
        if not wanted:
            raise Invalid("underlying", "Give an underlying, e.g. NIFTY.")
        if segment is not None and segment not in UNDERLYING_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(UNDERLYING_SEGMENTS)}.")
        segments = [segment] if segment else list(FO_SEGMENTS + (CASH_SEGMENTS if cash else ()))
        items = self._underlyings(wanted)
        for seg in segments:
            if seg in items:
                return items[seg]
        where = segment or ("F&O" if not cash else "F&O or cash")
        elsewhere = [s for s in UNDERLYING_SEGMENTS if s not in segments and s in items]
        message = f"No underlying {name.strip()} in {where} on {self.day.isoformat()}."
        if elsewhere:
            message += f" It is listed in {', '.join(elsewhere)}."
        else:
            close = self._suggest(wanted, segments)
            if close:
                message += f" Did you mean {', '.join(close)}?"
        raise NotFound(message)

    def _suggest(self, wanted: str, segments: list[str]) -> list[str]:
        names: list[str] = []
        for seg in segments:
            names += self._names_in(seg)
        prefix = sorted({n for n in names if n.upper().startswith(wanted)}, key=len)[:3]
        close = difflib.get_close_matches(wanted, [n.upper() for n in names], n=5, cutoff=0.75)
        upper = {n.upper(): n for n in names}
        return list(dict.fromkeys(prefix + [upper[c] for c in close]))[:5]

    def expiries(
        self, underlying: str, segment: str | None = None, kind: str | None = None
    ) -> list[ExpiryInfo]:
        item = self._fo(underlying, segment)
        if kind is None:
            return self._merge(item.expiries)
        if kind not in KINDS:
            raise Invalid("type", "Use OPT or FUT.")
        if kind not in item.expiries:
            label = "options" if kind == "OPT" else "futures"
            raise NotFound(f"{item.name} has no {label} in {item.segment} on {self.day.isoformat()}.")
        return list(item.expiries[kind])

    def _contracts(
        self, item: Underlying, types: tuple[str, ...], expiry: date | None = None
    ) -> list[Instrument]:
        return [
            row
            for row in self._name_rows(item.name.upper())
            if row.segment == item.segment
            and row.name == item.name
            and row.instrument_type in types
            and (expiry is None or row.expiry == expiry)
        ]

    def chain(
        self,
        underlying: str,
        expiry: str | date | None = None,
        segment: str | None = None,
        brokers=None,
    ) -> Chain:
        item = self._fo(underlying, segment)
        info = self.pick_expiry(item, "OPT", expiry)
        rows: dict = {}
        future = None
        for leg in self._contracts(item, DERIVATIVE_TYPES, info.expiry):
            if leg.instrument_type == "FUT":
                future = leg
                continue
            row = rows.setdefault(leg.strike, ChainRow(leg.strike, None, None))
            if leg.instrument_type == "CE":
                row.ce = leg
            else:
                row.pe = leg
        ordered = [rows[s] for s in sorted(rows)]
        gaps = Counter(b.strike - a.strike for a, b in zip(ordered, ordered[1:], strict=False))
        steps = sorted(gaps.items(), key=lambda t: (-t[1], t[0]))
        return Chain(
            day=self.day,
            underlying=item.name,
            segment=item.segment,
            exchange=item.exchange,
            expiry=info,
            brokers=(),
            rows=ordered,
            strike_step=steps[0][0] if steps else None,
            strike_steps=steps,
            future=future,
        )

    def futures(self, underlying: str, segment: str | None = None) -> list[Instrument]:
        item = self._fo(underlying, segment)
        if "FUT" not in item.expiries:
            raise NotFound(f"{item.name} has no futures in {item.segment} on {self.day.isoformat()}.")
        return sorted(self._contracts(item, ("FUT",)), key=lambda row: row.expiry)

    def resolve(
        self,
        underlying: str,
        instrument_type: str,
        *,
        segment: str | None = None,
        expiry: str | date | None = "nearest",
        strike=None,
    ) -> Instrument:
        kind_type = (instrument_type or "").strip().upper()
        if kind_type not in DERIVATIVE_TYPES:
            raise Invalid("type", "Use CE, PE or FUT.")
        item = self._fo(underlying, segment)
        if kind_type == "FUT":
            if strike not in (None, ""):
                raise Invalid("strike", "Futures don't have a strike.")
            info = self.pick_expiry(item, "FUT", expiry)
            found = self._contracts(item, ("FUT",), info.expiry)
            if not found:
                raise NotFound(f"No {item.name} future expiring {info.expiry.isoformat()}.")
            return found[0]
        if strike in (None, ""):
            raise Invalid("strike", "Options need a strike.")
        price = parse_strike(strike)
        info = self.pick_expiry(item, "OPT", expiry)
        listed = self._contracts(item, (kind_type,), info.expiry)
        for row in listed:
            if row.strike == price:
                return row
        strikes = sorted({row.strike for row in listed if row.strike is not None})
        message = f"No {item.name} {_strike_text(price)} {kind_type} expiring {info.expiry.isoformat()}."
        if strikes:
            i = bisect_left(strikes, price)
            near = strikes[max(0, i - 2) : i + 2]
            message += (
                f" {len(strikes)} strikes from {_strike_text(strikes[0])} to {_strike_text(strikes[-1])};"
                f" closest: {', '.join(_strike_text(s) for s in near)}."
            )
        raise NotFound(message)

    def resolve_symbol(self, symbol: str, segment: str = "NSE_EQ") -> Instrument:
        if segment not in SYMBOL_SEGMENTS:
            raise Invalid("segment", f"For a symbol use one of {', '.join(SYMBOL_SEGMENTS)}.")
        wanted = (symbol or "").strip().upper()
        if not wanted:
            raise Invalid("symbol", "Give a symbol, e.g. RELIANCE.")
        with self._lock:
            found = self._symbols.get(wanted)
            if found is None:
                found = self._symbols[wanted] = self._find_symbols(wanted)
                while len(self._symbols) > self._keys_kept:
                    self._symbols.popitem(last=False)
            else:
                self._symbols.move_to_end(wanted)
        if segment in found:
            return found[segment]
        raise SymbolNotFound(self, symbol.strip(), wanted, segment)

    def _find_symbols(self, wanted: str) -> dict[str, Instrument]:
        best: dict[str, Instrument] = {}
        for row in self._symbol_query(wanted):
            best.setdefault(row.segment, row)
        return best

    def symbol_hint(self, symbol: str, wanted: str, segment: str) -> str:
        names = sorted({n.upper() for n in self._names_query(segment, False)})
        close = difflib.get_close_matches(wanted, names, n=5, cutoff=0.75)
        prefix = sorted((n for n in names if n.startswith(wanted)), key=len)[:3]
        hints = list(dict.fromkeys(prefix + close))[:5]
        message = f"No {symbol} in {segment} on {self.day.isoformat()}."
        if hints:
            message += f" Did you mean {', '.join(hints)}?"
        return message

    def get(self, key: str) -> Instrument | None:
        wanted = key.strip().upper()
        with self._lock:
            if wanted in self._keys:
                self._keys.move_to_end(wanted)
                return self._keys[wanted]
            for rows in self._rows.values():
                for row in rows:
                    if row.key == wanted:
                        return row
            found = self._key_query(wanted)
            self._keys[wanted] = found[0] if found else None
            while len(self._keys) > self._keys_kept:
                self._keys.popitem(last=False)
            return self._keys[wanted]


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"d": str(value)}
    if isinstance(value, date):
        return {"t": value.isoformat()}
    return value


def _typed(value: Any) -> Any:
    if isinstance(value, dict):
        if "d" in value:
            return Decimal(value["d"])
        if "t" in value:
            return date.fromisoformat(value["t"])
        raise ValueError("Unknown instrument field.")
    return value


def encode_answer(found: list) -> list:
    return [
        [_plain(getattr(item, column)) for column in COLUMNS] if isinstance(item, Instrument) else item
        for item in found
    ]


def decode_rows(rows: list) -> list[Instrument]:
    return [Instrument(*(_typed(value) for value in row)) for row in rows]


class InstrumentLookupFailed(RuntimeError):
    pass


class InstrumentPipe:
    def __init__(self, connection: Any, timeout: float = ANSWER_TIMEOUT):
        self._connection = connection
        self._timeout = timeout
        self._lock = threading.Lock()
        self._asked = 0

    def ask(self, day: str, kind: str, value: str) -> list:
        if len(value) > MAX_LOOKUP:
            return []
        with self._lock:
            self._asked += 1
            ident = self._asked
            try:
                self._connection.send_bytes(json.dumps([ident, day, kind, value]).encode())
                deadline = monotonic() + self._timeout
                while True:
                    left = deadline - monotonic()
                    if left <= 0 or not self._connection.poll(left):
                        raise InstrumentLookupFailed("The strategy service didn't answer an instrument lookup in time.")
                    reply = json.loads(self._connection.recv_bytes())
                    if isinstance(reply, list) and len(reply) == 3 and reply[0] == ident:
                        break
            except (EOFError, OSError, ValueError) as exc:
                raise InstrumentLookupFailed(f"The instrument lookup failed ({type(exc).__name__}).") from None
        if reply[1] != "ok":
            raise InstrumentLookupFailed(str(reply[2]))
        return reply[2]


class RemoteInstrumentReader(InstrumentReader):
    def __init__(self, folder: Path | str, pipe: InstrumentPipe, names: int = 32, keys: int = 4096):
        super().__init__(folder, names, keys)
        self._pipe = pipe

    def _ask(self, kind: str, value: str) -> list:
        return self._pipe.ask(self.folder.name, kind, value)

    def _name_query(self, wanted: str) -> list[Instrument]:
        return decode_rows(self._ask("name", wanted))

    def _names_query(self, segment: str, derivatives: bool) -> list[str]:
        return [str(name) for name in self._ask("derivative_names" if derivatives else "names", segment)]

    def _symbol_query(self, wanted: str) -> list[Instrument]:
        return decode_rows(self._ask("symbol", wanted))

    def _key_query(self, key: str) -> list[Instrument]:
        return decode_rows(self._ask("key", key))


class InstrumentFiles:
    folder = CatalogCache.folder

    def __init__(self, data_dir: Path | str, keep: int = 2, pipe: InstrumentPipe | None = None):
        self.data_dir = Path(data_dir)
        self.keep = max(1, keep)
        self.pipe = pipe
        self._items: OrderedDict[str, InstrumentReader] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, day: date | None = None) -> InstrumentReader:
        folder = self.folder(day)
        name = folder.name
        signature = _signature(folder / INSTRUMENTS_FILE)
        with self._lock:
            reader = self._items.get(name)
            if reader is None or reader.signature != signature:
                reader = self._items[name] = (
                    InstrumentReader(folder) if self.pipe is None else RemoteInstrumentReader(folder, self.pipe)
                )
            self._items.move_to_end(name)
            current = current_dir(self.data_dir)
            while len(self._items) > self.keep:
                oldest = next((k for k in self._items if current is None or k != current.name), None)
                if oldest is None:
                    break
                del self._items[oldest]
            return reader

    def cached_days(self) -> list[str]:
        with self._lock:
            return list(self._items)
