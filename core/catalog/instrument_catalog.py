from __future__ import annotations

import difflib
import hashlib
import os
import re
import threading
from bisect import bisect_left
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic

from .instruments import (
    ALL_SEGMENTS,
    BROKER_IDS,
    INSTRUMENT_COLUMNS,
    INSTRUMENTS_FILE,
    SEGMENTS,
    BrokerSymbol,
    Instrument,
    current_dir,
    instruments_root,
    symbols_file,
)

FO_SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO")
CASH_SEGMENTS = ("NSE_EQ", "BSE_EQ")
UNDERLYING_SEGMENTS = FO_SEGMENTS + CASH_SEGMENTS
OPTION_TYPES = ("CE", "PE")
KINDS = ("OPT", "FUT")
EXPIRY_RULES = ("nearest", "next", "monthly", "next_monthly")
BROKER_NAMES = {
    "angelone": "Angel One",
    "kite": "Zerodha Kite",
    "fyers": "FYERS",
    "fivepaisa": "5paisa",
    "pocketful": "Pocketful",
    "upstox": "Upstox",
    "arrow": "Arrow",
    "nubra": "Nubra",
    "kotak": "Kotak Neo",
}

_BROKER_FIELDS = ("symbol", "token", "exchange", "lot_size", "freeze_qty", "qty_multiplier")
_DAY_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")
UNNEST_FROM = 100
FINGERPRINT_FOR = 1.0


class NotFound(LookupError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class Invalid(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


class NoInstruments(NotFound):
    pass


class DayNotKept(NotFound):
    pass


@dataclass(slots=True, frozen=True)
class ExpiryInfo:
    expiry: date
    days_to_expiry: int
    monthly: bool
    options: bool
    futures: bool
    strike_count: int
    lot_size: int | None
    freeze_qty: int | None = None
    max_order_qty: int | None = None


@dataclass(slots=True)
class Underlying:
    name: str
    segment: str
    exchange: str
    types: tuple[str, ...]
    lot_size: int | None
    nearest_expiry: date | None
    expiry_count: int
    key: str | None = None
    underlying_key: str | None = None
    freeze_qty: int | None = None
    max_order_qty: int | None = None
    expiries: dict[str, list[ExpiryInfo]] = field(default_factory=dict, repr=False)

    def limit_changes(self) -> list[ExpiryInfo]:
        infos = self.expiries.get("OPT") or self.expiries.get("FUT") or []
        changes = []
        for before, after in zip(infos, infos[1:], strict=False):
            if (after.lot_size, after.freeze_qty, after.max_order_qty) != (
                before.lot_size,
                before.freeze_qty,
                before.max_order_qty,
            ):
                changes.append(after)
        return changes


@dataclass(slots=True)
class ChainRow:
    strike: Decimal
    ce: Instrument | None
    pe: Instrument | None


@dataclass(slots=True)
class Chain:
    day: date
    underlying: str
    segment: str
    exchange: str
    expiry: ExpiryInfo
    brokers: tuple[str, ...]
    rows: list[ChainRow]
    strike_step: Decimal | None
    strike_steps: list[tuple[Decimal, int]]
    future: Instrument | None

    @property
    def strikes(self) -> list[Decimal]:
        return [row.strike for row in self.rows]


@dataclass(slots=True)
class FormatExample:
    key: str
    symbol: str
    display_name: str


@dataclass(slots=True)
class SymbolFormat:
    broker: str
    exchange: str
    kind: str
    pattern: str
    description: str
    examples: list[FormatExample]
    total: int
    matched: int | None


def nearest_strike(strikes: Iterable[Decimal], price: Decimal | float) -> Decimal:
    ordered = sorted(strikes)
    if not ordered:
        raise NotFound("There are no strikes to choose from.")
    price = Decimal(str(price))
    i = bisect_left(ordered, price)
    candidates = ordered[max(0, i - 1) : i + 1]
    return min(candidates, key=lambda s: (abs(s - price), s))


def parse_strike(value: str | Decimal | float | int) -> Decimal:
    if isinstance(value, str) and value.strip().upper() in {"ATM", "ITM", "OTM"}:
        raise Invalid(
            "strike",
            "ATM/ITM/OTM strikes need live prices, which aren't available yet. Pass the strike price.",
        )
    try:
        strike = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise Invalid("strike", f"{value!r} isn't a strike price.") from None
    if not strike.is_finite() or strike <= 0:
        raise Invalid("strike", "The strike must be a positive number.")
    return strike


def _strike_text(strike: Decimal) -> str:
    return f"{strike.normalize():f}"


def _days(days: Iterable[date]) -> str:
    days = list(days)
    shown = ", ".join(d.isoformat() for d in days[:12])
    return shown + (f" and {len(days) - 12} more" if len(days) > 12 else "")


class Catalog:
    def __init__(self, day: date, folder: Path, con, brokers: tuple[str, ...]):
        self.day = day
        self.folder = folder
        self.brokers = brokers
        self._con = con
        self._columns = list(INSTRUMENT_COLUMNS) + [f"{b}__{f}" for b in brokers for f in _BROKER_FIELDS]
        self._select = ", ".join(f'"{c}"' for c in self._columns)
        width = len(_BROKER_FIELDS)
        self._offsets = {b: len(INSTRUMENT_COLUMNS) + n * width for n, b in enumerate(brokers)}
        self.underlyings: dict[tuple[str, str], Underlying] = {}
        self._names: dict[str, dict[str, str]] = {s: {} for s in UNDERLYING_SEGMENTS}
        self._formats: list[SymbolFormat] | None = None
        self._formats_lock = threading.Lock()

    @classmethod
    def open(cls, folder: Path | str) -> Catalog:
        import duckdb

        folder = Path(folder).resolve()
        if not (folder / INSTRUMENTS_FILE).is_file():
            raise NoInstruments(f"No instrument list in {folder.name}.")
        brokers = tuple(b for b in BROKER_IDS if (folder / symbols_file(b)).is_file())
        statements = _build_statements(brokers)
        try:
            con = _open_file(duckdb, folder, statements)
        except (OSError, duckdb.IOException):
            con = duckdb.connect(config={"threads": 1})
            _build(con, folder, statements)
        catalog = cls(date.fromisoformat(folder.name), folder, con, brokers)
        catalog._index()
        return catalog

    def _index(self) -> None:
        cur = self._con.cursor()
        fo = ", ".join(f"'{s}'" for s in FO_SEGMENTS)
        rows = cur.execute(
            "SELECT segment, name, CASE WHEN instrument_type = 'FUT' THEN 'FUT' ELSE 'OPT' END AS kind, "
            "expiry, count(DISTINCT strike), min(lot_size), list(DISTINCT instrument_type), "
            "min(freeze_qty), min(max_order_qty) "
            f"FROM inst WHERE segment IN ({fo}) AND expiry IS NOT NULL "
            "AND instrument_type IN ('FUT', 'CE', 'PE') GROUP BY ALL ORDER BY segment, name, kind, expiry"
        ).fetchall()
        per: dict[tuple[str, str], dict[str, list[tuple]]] = {}
        types: dict[tuple[str, str], set[str]] = {}
        for segment, name, kind, expiry, strikes, lot, kinds, freeze, max_qty in rows:
            per.setdefault((segment, name), {}).setdefault(kind, []).append((expiry, strikes, lot, freeze, max_qty))
            types.setdefault((segment, name), set()).update(kinds)

        spot: dict[tuple[str, str], str] = {}
        cash = cur.execute(
            "SELECT key, segment, name, series, lot_size FROM inst "
            "WHERE segment IN ('NSE_EQ', 'BSE_EQ', 'NSE_INDEX', 'BSE_INDEX') "
            "ORDER BY segment, name, CASE WHEN series = 'EQ' THEN 0 ELSE 1 END, key"
        ).fetchall()
        for key, segment, name, _series, _lot in cash:
            spot.setdefault((segment, name.upper()), key)

        for (segment, name), kinds in per.items():
            exchange = SEGMENTS[segment]
            infos: dict[str, list[ExpiryInfo]] = {}
            futures = {item[0] for item in kinds.get("FUT", [])}
            options = {item[0] for item in kinds.get("OPT", [])}
            for kind, items in kinds.items():
                last_of_month: dict[tuple[int, int], date] = {}
                for expiry, *_ in items:
                    last_of_month[(expiry.year, expiry.month)] = expiry
                infos[kind] = [
                    ExpiryInfo(
                        expiry=expiry,
                        days_to_expiry=(expiry - self.day).days,
                        monthly=last_of_month[(expiry.year, expiry.month)] == expiry,
                        options=expiry in options,
                        futures=expiry in futures,
                        strike_count=strikes if kind == "OPT" else 0,
                        lot_size=lot,
                        freeze_qty=freeze,
                        max_order_qty=max_qty,
                    )
                    for expiry, strikes, lot, freeze, max_qty in items
                ]
            merged = self._merge(infos)
            nearest = merged[0] if merged else None
            underlying_key = None
            if segment != "MCX_FO":
                underlying_key = spot.get((f"{exchange}_INDEX", name.upper())) or spot.get(
                    (f"{exchange}_EQ", name.upper())
                )
            first = (infos.get("OPT") or infos.get("FUT") or [None])[0]
            freeze, max_qty = (first.freeze_qty, first.max_order_qty) if first else (None, None)
            self.underlyings[(segment, name)] = Underlying(
                name=name,
                segment=segment,
                exchange=exchange,
                types=tuple(t for t in ("FUT", "CE", "PE") if t in types[(segment, name)]),
                lot_size=nearest.lot_size if nearest else None,
                nearest_expiry=nearest.expiry if nearest else None,
                expiry_count=len(merged),
                underlying_key=underlying_key,
                freeze_qty=freeze,
                max_order_qty=max_qty,
                expiries=infos,
            )
        for key, segment, name, _series, _lot in cash:
            if segment in CASH_SEGMENTS and (segment, name) not in self.underlyings:
                self.underlyings[(segment, name)] = Underlying(
                    name=name,
                    segment=segment,
                    exchange=SEGMENTS[segment],
                    types=("EQ",),
                    lot_size=1,
                    nearest_expiry=None,
                    expiry_count=0,
                    key=key,
                    underlying_key=key,
                )
        for segment, name in self.underlyings:
            self._names[segment].setdefault(name.upper(), name)

    @staticmethod
    def _merge(infos: dict[str, list[ExpiryInfo]]) -> list[ExpiryInfo]:
        by_day: dict[date, ExpiryInfo] = {}
        for kind in KINDS:
            for info in infos.get(kind, []):
                seen = by_day.get(info.expiry)
                if seen is None:
                    by_day[info.expiry] = info
                else:
                    by_day[info.expiry] = ExpiryInfo(
                        expiry=info.expiry,
                        days_to_expiry=info.days_to_expiry,
                        monthly=seen.monthly or info.monthly,
                        options=seen.options or info.options,
                        futures=seen.futures or info.futures,
                        strike_count=max(seen.strike_count, info.strike_count),
                        lot_size=seen.lot_size or info.lot_size,
                        freeze_qty=seen.freeze_qty or info.freeze_qty,
                        max_order_qty=seen.max_order_qty or info.max_order_qty,
                    )
        return [by_day[d] for d in sorted(by_day)]

    def underlying(self, name: str, segment: str | None = None, *, cash: bool = False) -> Underlying:
        wanted = (name or "").strip().upper()
        if not wanted:
            raise Invalid("underlying", "Give an underlying, e.g. NIFTY.")
        if segment is not None and segment not in UNDERLYING_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(UNDERLYING_SEGMENTS)}.")
        segments = [segment] if segment else list(FO_SEGMENTS + (CASH_SEGMENTS if cash else ()))
        for seg in segments:
            found = self._names[seg].get(wanted)
            if found is not None:
                return self.underlyings[(seg, found)]
        where = segment or ("F&O" if not cash else "F&O or cash")
        elsewhere = [s for s in UNDERLYING_SEGMENTS if s not in segments and wanted in self._names[s]]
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
            names += self._names[seg].values()
        prefix = sorted({n for n in names if n.upper().startswith(wanted)}, key=len)[:3]
        close = difflib.get_close_matches(wanted, [n.upper() for n in names], n=5, cutoff=0.75)
        upper = {n.upper(): n for n in names}
        out = list(dict.fromkeys(prefix + [upper[c] for c in close]))
        return out[:5]

    def list_underlyings(self, segment: str | None = None, q: str | None = None) -> list[Underlying]:
        if segment is not None and segment not in UNDERLYING_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(UNDERLYING_SEGMENTS)}.")
        order = {s: n for n, s in enumerate(UNDERLYING_SEGMENTS)}
        wanted = (q or "").strip().upper()
        out = []
        for (seg, name), item in self.underlyings.items():
            if segment is not None and seg != segment:
                continue
            upper = name.upper()
            if wanted:
                if upper == wanted:
                    rank = 0
                elif upper.startswith(wanted):
                    rank = 1
                elif wanted in upper:
                    rank = 2
                else:
                    continue
            else:
                rank = 0
            out.append((rank, order[seg], upper, item))
        out.sort(key=lambda t: t[:3])
        return [t[3] for t in out]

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

    def _fo(self, underlying: str, segment: str | None) -> Underlying:
        if segment is not None and segment not in FO_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(FO_SEGMENTS)}.")
        return self.underlying(underlying, segment)

    def pick_expiry(self, item: Underlying, kind: str, rule: str | date | None) -> ExpiryInfo:
        expiries = item.expiries.get(kind, [])
        label = "option" if kind == "OPT" else "futures"
        if not expiries:
            raise NotFound(
                f"{item.name} has no {label} contracts in {item.segment} on {self.day.isoformat()}."
            )
        rule = rule or "nearest"
        if isinstance(rule, str):
            text = rule.strip().lower()
            if text in EXPIRY_RULES:
                pool = [e for e in expiries if e.monthly] if "monthly" in text else expiries
                index = 1 if text.startswith("next") else 0
                if len(pool) <= index:
                    raise NotFound(f"{item.name} has no {text.replace('_', ' ')} {label} expiry.")
                return pool[index]
            try:
                rule = date.fromisoformat(text)
            except ValueError:
                raise Invalid(
                    "expiry", "Use nearest, next, monthly, next_monthly or a date (YYYY-MM-DD)."
                ) from None
        for info in expiries:
            if info.expiry == rule:
                return info
        raise NotFound(
            f"No {label} expiry on {rule.isoformat()} for {item.name} in {item.segment}. "
            f"Expiries: {_days(e.expiry for e in expiries)}."
        )

    def _rows(self, where: str, params: list, wanted: Iterable[str] | None = None) -> list[Instrument]:
        rows = self._con.cursor().execute(f"SELECT {self._select} FROM inst WHERE {where}", params).fetchall()
        wanted = None if wanted is None else [b for b in self.brokers if b in set(wanted)]
        return [self._instrument(row, wanted) for row in rows]

    def _instrument(self, row: tuple, wanted: Iterable[str] | None = None) -> Instrument:
        instrument = Instrument(*row[: len(INSTRUMENT_COLUMNS)])
        for broker in self.brokers if wanted is None else wanted:
            start = self._offsets[broker]
            values = row[start : start + len(_BROKER_FIELDS)]
            if values[0] is not None:
                instrument.brokers[broker] = BrokerSymbol(*values)
        return instrument

    def get(self, key: str) -> Instrument | None:
        rows = self._rows("key = ?", [key.strip().upper()])
        return rows[0] if rows else None

    def get_many(self, keys: Iterable[str]) -> dict[str, Instrument]:
        wanted = list(dict.fromkeys(k.strip().upper() for k in keys if k))
        if not wanted:
            return {}
        if len(wanted) == 1:
            rows = self._rows("key = ?", wanted)
        elif len(wanted) < UNNEST_FROM:
            rows = self._rows("list_contains(?, key)", [wanted])
        else:
            rows = self._rows("key IN (SELECT unnest(?::VARCHAR[]))", [wanted])
        return {row.key: row for row in rows}

    def contracts(
        self,
        segment: str,
        names: Iterable[str],
        expiries: Iterable[date] | None = None,
        types: Iterable[str] = ("CE", "PE", "FUT"),
    ) -> list[Instrument]:
        names, types = list(names), list(types)
        days = None if expiries is None else list(expiries)
        if not names or not types or days == []:
            return []
        where = "segment = ? AND list_contains(?, name) AND list_contains(?, instrument_type)"
        params: list = [segment, names, types]
        if days is not None:
            where += " AND list_contains(?, expiry)"
            params.append(days)
        return self._rows(where + " ORDER BY name, expiry, strike NULLS FIRST, instrument_type", params)

    def chain(
        self,
        underlying: str,
        expiry: str | date | None = None,
        segment: str | None = None,
        brokers: Iterable[str] | None = None,
    ) -> Chain:
        item = self._fo(underlying, segment)
        info = self.pick_expiry(item, "OPT", expiry)
        wanted = tuple(self.brokers if brokers is None else [b for b in self.brokers if b in set(brokers)])
        legs = self._rows(
            "segment = ? AND name = ? AND expiry = ? AND instrument_type IN ('CE', 'PE', 'FUT') "
            "ORDER BY strike NULLS FIRST, instrument_type",
            [item.segment, item.name, info.expiry],
            wanted,
        )
        rows: dict[Decimal, ChainRow] = {}
        future = None
        for leg in legs:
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
            brokers=wanted,
            rows=ordered,
            strike_step=steps[0][0] if steps else None,
            strike_steps=steps,
            future=future,
        )

    def derivatives(self, segments: Iterable[str] = FO_SEGMENTS) -> list[tuple]:
        return (
            self._con.cursor()
            .execute(
                "SELECT key, segment, name, instrument_type, expiry, strike FROM inst "
                "WHERE list_contains(?, segment) AND instrument_type IN ('CE', 'PE', 'FUT') "
                "AND expiry IS NOT NULL ORDER BY segment, name, expiry, strike NULLS FIRST, instrument_type",
                [list(segments)],
            )
            .fetchall()
        )

    def futures(self, underlying: str, segment: str | None = None) -> list[Instrument]:
        item = self._fo(underlying, segment)
        if "FUT" not in item.expiries:
            raise NotFound(f"{item.name} has no futures in {item.segment} on {self.day.isoformat()}.")
        return self._rows(
            "segment = ? AND name = ? AND instrument_type = 'FUT' ORDER BY expiry", [item.segment, item.name]
        )

    def resolve(
        self,
        underlying: str,
        instrument_type: str,
        *,
        segment: str | None = None,
        expiry: str | date | None = "nearest",
        strike: str | Decimal | float | None = None,
    ) -> Instrument:
        kind_type = (instrument_type or "").strip().upper()
        if kind_type not in ("CE", "PE", "FUT"):
            raise Invalid("type", "Use CE, PE or FUT.")
        item = self._fo(underlying, segment)
        if kind_type == "FUT":
            if strike not in (None, ""):
                raise Invalid("strike", "Futures don't have a strike.")
            info = self.pick_expiry(item, "FUT", expiry)
            found = self._rows(
                "segment = ? AND name = ? AND expiry = ? AND instrument_type = 'FUT'",
                [item.segment, item.name, info.expiry],
            )
            if not found:
                raise NotFound(f"No {item.name} future expiring {info.expiry.isoformat()}.")
            return found[0]
        if strike in (None, ""):
            raise Invalid("strike", "Options need a strike.")
        price = parse_strike(strike)
        info = self.pick_expiry(item, "OPT", expiry)
        found = self._rows(
            "segment = ? AND name = ? AND expiry = ? AND instrument_type = ? AND strike = ?",
            [item.segment, item.name, info.expiry, kind_type, price],
        )
        if found:
            return found[0]
        strikes = [
            r[0]
            for r in self._con.cursor()
            .execute(
                "SELECT DISTINCT strike FROM inst WHERE segment = ? AND name = ? AND expiry = ? "
                "AND instrument_type = ? ORDER BY strike",
                [item.segment, item.name, info.expiry, kind_type],
            )
            .fetchall()
        ]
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
        allowed = CASH_SEGMENTS + ("NSE_INDEX", "BSE_INDEX", "MCX_INDEX")
        if segment not in allowed:
            raise Invalid("segment", f"For a symbol use one of {', '.join(allowed)}.")
        wanted = (symbol or "").strip().upper()
        if not wanted:
            raise Invalid("symbol", "Give a symbol, e.g. RELIANCE.")
        found = self._rows(
            "segment = ? AND (upper(name) = ? OR upper(symbol) = ? OR upper(display_name) = ?) "
            "ORDER BY CASE WHEN upper(name) = ? THEN 0 ELSE 1 END, "
            "CASE WHEN series = 'EQ' THEN 0 ELSE 1 END, key LIMIT 1",
            [segment, wanted, wanted, wanted, wanted],
        )
        if found:
            return found[0]
        names = [
            r[0]
            for r in self._con.cursor()
            .execute("SELECT DISTINCT upper(name) FROM inst WHERE segment = ?", [segment])
            .fetchall()
        ]
        close = difflib.get_close_matches(wanted, names, n=5, cutoff=0.75)
        prefix = sorted((n for n in names if n.startswith(wanted)), key=len)[:3]
        hints = list(dict.fromkeys(prefix + close))[:5]
        message = f"No {symbol.strip()} in {segment} on {self.day.isoformat()}."
        if hints:
            message += f" Did you mean {', '.join(hints)}?"
        raise NotFound(message)

    def by_token(self, segment: str, token: int | str) -> Instrument:
        if segment not in ALL_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(ALL_SEGMENTS)}.")
        try:
            number = int(str(token).strip())
        except ValueError:
            raise Invalid("token", "The exchange token is a whole number, e.g. 64397.") from None
        found = self._rows("segment = ? AND token = ?", [segment, number])
        if not found:
            raise NotFound(f"No instrument with token {number} in {segment} on {self.day.isoformat()}.")
        return found[0]

    def by_broker(
        self,
        broker: str,
        *,
        symbol: str | None = None,
        token: str | None = None,
        segment: str | None = None,
    ) -> Instrument:
        if broker not in BROKER_IDS:
            raise Invalid("broker", f"Use one of {', '.join(BROKER_IDS)}.")
        if broker not in self.brokers:
            raise NotFound(
                f"{BROKER_NAMES[broker]}'s instrument list isn't downloaded for {self.day.isoformat()}"
                " (it is downloaded once you have an account with them)."
            )
        if segment is not None and segment not in ALL_SEGMENTS:
            raise Invalid("segment", f"Use one of {', '.join(ALL_SEGMENTS)}.")
        if bool(symbol and symbol.strip()) == bool(token and str(token).strip()):
            raise Invalid("symbol", "Give either a symbol or a token.")
        extra, params = ("", []) if segment is None else (" AND segment = ?", [segment])
        if token:
            text = str(token).strip()
            found = self._rows(f'"{broker}__token" = ?{extra} ORDER BY key', [text, *params])
            asked = f"token {text}"
        else:
            text = symbol.strip().upper()
            found = self._rows(f'upper("{broker}__symbol") = ?{extra} ORDER BY key', [text, *params])
            if not found and ":" in text and broker != "fyers":
                exchange, _, bare = text.partition(":")
                found = self._rows(
                    f'upper("{broker}__symbol") = ? AND upper("{broker}__exchange") = ?{extra} ORDER BY key',
                    [bare.strip(), exchange.strip(), *params],
                )
            asked = f"symbol {symbol.strip()}"
        where = f" in {segment}" if segment else ""
        if not found:
            raise NotFound(f"No {BROKER_NAMES[broker]} {asked}{where} on {self.day.isoformat()}.")
        if len(found) > 1:
            keys = ", ".join(f"{i.key} ({i.segment})" for i in found[:6])
            raise Invalid(
                "segment",
                f"{BROKER_NAMES[broker]} {asked} matches {len(found)} instruments: {keys}. Add a segment.",
            )
        return found[0]

    def formats(self) -> list[SymbolFormat]:
        with self._formats_lock:
            if self._formats is None:
                self._formats = self._build_formats()
            return self._formats

    def _build_formats(self) -> list[SymbolFormat]:
        cols = ", ".join(f'"{b}__symbol"' for b in self.brokers)
        rows = (
            self._con.cursor()
            .execute(
                "SELECT key, segment, exchange, name, series, instrument_type, expiry, strike, display_name, "
                f"{cols} FROM inst"
            )
            .fetchall()
        )
        monthly: dict[tuple[str, str, str], set[date]] = {}
        for (segment, name), item in self.underlyings.items():
            for kind, infos in item.expiries.items():
                monthly[(segment, name, kind)] = {i.expiry for i in infos if i.monthly}
        groups: dict[tuple[str, str, str], dict] = {}
        for row in rows:
            key, segment, exchange, name, series, itype, expiry, strike, display = row[:9]
            if itype == "INDEX":
                kind = "index"
            elif itype == "EQ":
                kind = "cash"
            elif itype == "FUT":
                kind = "future"
            else:
                is_monthly = expiry in monthly.get((segment, name, "OPT"), ())
                kind = "monthly_option" if is_monthly else "weekly_option"
            fields = _Fields(name, series, exchange, expiry, strike, itype)
            for n, broker in enumerate(self.brokers):
                symbol = row[9 + n]
                if symbol is None:
                    continue
                spec = _FORMATS.get((broker, exchange, kind))
                if spec is None:
                    continue
                group = groups.setdefault(
                    (broker, exchange, kind), {"total": 0, "matched": 0, "examples": [], "preferred": []}
                )
                group["total"] += 1
                if spec.render is not None:
                    expected = spec.render(fields)
                    ok = (
                        expected.fullmatch(symbol) is not None
                        if isinstance(expected, re.Pattern)
                        else expected == symbol
                    )
                    group["matched"] += ok
                example = FormatExample(key, symbol, display)
                bucket = "preferred" if name in _EXAMPLE_NAMES else "examples"
                if len(group[bucket]) < 2:
                    group[bucket].append(example)
        out = []
        for broker in self.brokers:
            for (b, exchange, kind), spec in _FORMATS.items():
                if b != broker or (b, exchange, kind) not in groups:
                    continue
                group = groups[(b, exchange, kind)]
                out.append(
                    SymbolFormat(
                        broker=broker,
                        exchange=exchange,
                        kind=kind,
                        pattern=spec.pattern,
                        description=spec.description,
                        examples=(group["preferred"] + group["examples"])[:2],
                        total=group["total"],
                        matched=group["matched"] if spec.render is not None else None,
                    )
                )
        return out


MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
WEEK_MONTHS = "123456789OND"
_EXAMPLE_NAMES = {"NIFTY", "SENSEX", "CRUDEOIL", "GOLDM", "SBIN", "RELIANCE"}


@dataclass(slots=True, frozen=True)
class _Fields:
    name: str
    series: str | None
    exchange: str
    expiry: date | None
    strike: Decimal | None
    type: str

    @property
    def yy(self) -> str:
        return f"{self.expiry.year % 100:02d}"

    @property
    def mon(self) -> str:
        return MONTHS[self.expiry.month - 1]

    @property
    def dd(self) -> str:
        return f"{self.expiry.day:02d}"

    @property
    def strike_text(self) -> str:
        return _strike_text(self.strike)


@dataclass(slots=True, frozen=True)
class _Spec:
    pattern: str
    description: str
    render: Callable[[_Fields], str | re.Pattern] | None


def _kite_cash(f: _Fields) -> str:
    return f.name if f.exchange == "BSE" or f.series in (None, "EQ") else f"{f.name}-{f.series}"


def _kite_future(f: _Fields) -> str:
    return f"{f.name}{f.yy}{f.mon}FUT"


def _kite_monthly(f: _Fields) -> str:
    return f"{f.name}{f.yy}{f.mon}{f.strike_text}{f.type}"


def _kite_weekly(f: _Fields) -> str:
    return f"{f.name}{f.yy}{WEEK_MONTHS[f.expiry.month - 1]}{f.dd}{f.strike_text}{f.type}"


def _angel_future(f: _Fields) -> str:
    return f"{f.name}{f.dd}{f.mon}{f.yy}FUT"


def _angel_option(f: _Fields) -> str:
    return f"{f.name}{f.dd}{f.mon}{f.yy}{f.strike_text}{f.type}"


def _paisa_future(f: _Fields) -> str:
    return f"{f.name} {f.dd} {f.mon} {f.expiry.year}"


def _paisa_option(f: _Fields) -> str:
    return f"{f.name} {f.dd} {f.mon} {f.expiry.year} {f.type} {f.strike:.2f}"


def _upstox_future(f: _Fields) -> str:
    return f"{f.name} FUT {f.dd} {f.mon} {f.yy}"


def _upstox_option(f: _Fields) -> str:
    return f"{f.name} {f.strike_text} {f.type} {f.dd} {f.mon} {f.yy}"


def _arrow_future(f: _Fields) -> str:
    return f"{f.name}{f.dd}{f.mon}{f.yy}F"


def _arrow_option(f: _Fields) -> str:
    return f"{f.name}{f.dd}{f.mon}{f.yy}{f.type[0]}{f.strike_text}"


def _prefixed(render: Callable[[_Fields], str]) -> Callable[[_Fields], str]:
    return lambda f: f"{f.exchange}:{render(f)}"


_KITE_FO = {
    "future": ("{NAME}{YY}{MON}FUT", "Underlying, 2-digit year, 3-letter month, FUT.", _kite_future),
    "monthly_option": (
        "{NAME}{YY}{MON}{STRIKE}{CE|PE}",
        "Underlying, 2-digit year, 3-letter month, strike (no trailing zeros), CE or PE.",
        _kite_monthly,
    ),
    "weekly_option": (
        "{NAME}{YY}{M}{DD}{STRIKE}{CE|PE}",
        "Underlying, 2-digit year, one-character month (1-9 for Jan-Sep, O, N, D), 2-digit day, "
        "strike, CE or PE.",
        _kite_weekly,
    ),
}


def _build_formats() -> dict[tuple[str, str, str], _Spec]:
    specs: dict[tuple[str, str, str], _Spec] = {}

    def add(broker, exchanges, kind, pattern, description, render):
        for exchange in exchanges:
            specs[(broker, exchange, kind)] = _Spec(pattern, description, render)

    add(
        "kite",
        ["NSE"],
        "cash",
        "{SYMBOL}",
        "NSE symbol; series other than EQ add -SERIES (e.g. -BE).",
        _kite_cash,
    )
    add("kite", ["BSE"], "cash", "{SYMBOL}", "BSE scrip id.", _kite_cash)
    add(
        "kite",
        ["NSE", "BSE", "MCX"],
        "index",
        "{INDEX NAME}",
        "Index name, e.g. NIFTY 50 (not tradable).",
        None,
    )
    for kind, (pattern, description, render) in _KITE_FO.items():
        exchanges = ["NSE", "BSE", "MCX"] if kind != "weekly_option" else ["NSE", "BSE"]
        add("kite", exchanges, kind, pattern, description + " Exchange NFO, BFO or MCX.", render)

    add(
        "fyers",
        ["NSE"],
        "cash",
        "NSE:{SYMBOL}-{SERIES}",
        "NSE symbol with its series.",
        lambda f: f"NSE:{f.name}-{f.series}",
    )
    add(
        "fyers",
        ["BSE"],
        "cash",
        "BSE:{SYMBOL}-{GROUP}",
        "BSE scrip id with its group (A, B, T, X...).",
        lambda f: re.compile(re.escape(f"BSE:{f.name}-") + r"[A-Z0-9]+"),
    )
    add(
        "fyers",
        ["NSE", "BSE", "MCX"],
        "index",
        "{EXCHANGE}:{INDEX}-INDEX",
        "e.g. NSE:NIFTY50-INDEX (not tradable).",
        None,
    )
    for kind, (pattern, description, render) in _KITE_FO.items():
        exchanges = ["NSE", "BSE", "MCX"] if kind != "weekly_option" else ["NSE", "BSE"]
        add(
            "fyers",
            exchanges,
            kind,
            "{EXCHANGE}:" + pattern,
            "Exchange prefix (NSE, BSE, MCX), then " + description[0].lower() + description[1:],
            _prefixed(render),
        )

    add(
        "angelone",
        ["NSE"],
        "cash",
        "{SYMBOL}-{SERIES}",
        "NSE symbol with its series, e.g. SBIN-EQ.",
        lambda f: f"{f.name}-{f.series}",
    )
    add("angelone", ["BSE"], "cash", "{SYMBOL}", "BSE scrip id.", lambda f: f.name)
    add(
        "angelone",
        ["NSE", "BSE", "MCX"],
        "index",
        "{INDEX NAME}",
        "Index name, e.g. Nifty 50 (not tradable).",
        None,
    )
    add(
        "angelone",
        ["NSE", "MCX"],
        "future",
        "{NAME}{DD}{MON}{YY}FUT",
        "Underlying, day, 3-letter month, 2-digit year, FUT.",
        _angel_future,
    )
    for kind in ("monthly_option", "weekly_option"):
        add(
            "angelone",
            ["NSE", "MCX"] if kind == "monthly_option" else ["NSE"],
            kind,
            "{NAME}{DD}{MON}{YY}{STRIKE}{CE|PE}",
            "Underlying, day, 3-letter month, 2-digit year, strike, CE or PE. Weekly and monthly look the same.",
            _angel_option,
        )
    for kind, (pattern, description, render) in _KITE_FO.items():
        add(
            "angelone",
            ["BSE"],
            kind,
            pattern,
            "BSE F&O uses Kite's style: " + description[0].lower() + description[1:],
            render,
        )

    add(
        "fivepaisa",
        ["NSE", "BSE"],
        "cash",
        "{SYMBOL}",
        "Scrip name; orders use the ScripCode (= exchange token).",
        lambda f: f.name,
    )
    add(
        "fivepaisa",
        ["NSE", "BSE", "MCX"],
        "future",
        "{NAME} {DD} {MON} {YYYY}",
        "Underlying, day, month, 4-digit year, spaces between. Orders use the ScripCode.",
        _paisa_future,
    )
    for kind in ("monthly_option", "weekly_option"):
        add(
            "fivepaisa",
            ["NSE", "BSE", "MCX"] if kind == "monthly_option" else ["NSE", "BSE"],
            kind,
            "{NAME} {DD} {MON} {YYYY} {CE|PE} {STRIKE.2f}",
            "Underlying, day, month, 4-digit year, CE or PE, strike with 2 decimals. Weekly and monthly "
            "look the same. Orders use the ScripCode.",
            _paisa_option,
        )

    add(
        "pocketful",
        ["NSE"],
        "cash",
        "{SYMBOL}-{SERIES}",
        "NSE symbol with its series, e.g. SBIN-EQ. Orders use the exchange token.",
        lambda f: f"{f.name}-{f.series}",
    )
    add(
        "pocketful",
        ["BSE"],
        "cash",
        "{SYMBOL}-{GROUP}",
        "BSE scrip id with its group (A, B, T, X...). Orders use the exchange token.",
        lambda f: re.compile(re.escape(f"{f.name}-") + r"[A-Z0-9]+"),
    )
    for kind, (pattern, description, render) in _KITE_FO.items():
        add(
            "pocketful",
            ["NSE", "BSE", "MCX"] if kind != "weekly_option" else ["NSE", "BSE"],
            kind,
            pattern,
            "Kite's style: " + description[0].lower() + description[1:] + " Orders use the exchange token.",
            render,
        )

    add(
        "upstox",
        ["NSE", "BSE"],
        "cash",
        "{SYMBOL}",
        "Trading symbol; orders use the instrument key (segment and ISIN, e.g. NSE_EQ|INE062A01020).",
        lambda f: f.name,
    )
    add(
        "upstox",
        ["NSE", "BSE"],
        "index",
        "{INDEX SYMBOL}",
        "Index symbol, e.g. NIFTY (not tradable).",
        None,
    )
    add(
        "upstox",
        ["NSE", "BSE", "MCX"],
        "future",
        "{NAME} FUT {DD} {MON} {YY}",
        "Underlying, FUT, day, month, 2-digit year, spaces between. Orders use the instrument key "
        "(segment|exchange token).",
        _upstox_future,
    )
    for kind in ("monthly_option", "weekly_option"):
        add(
            "upstox",
            ["NSE", "BSE", "MCX"] if kind == "monthly_option" else ["NSE", "BSE"],
            kind,
            "{NAME} {STRIKE} {CE|PE} {DD} {MON} {YY}",
            "Underlying, strike, CE or PE, day, month, 2-digit year, spaces between. Weekly and monthly "
            "look the same. Orders use the instrument key.",
            _upstox_option,
        )

    add(
        "arrow",
        ["NSE"],
        "cash",
        "{SYMBOL}-{SERIES}",
        "NSE symbol with its series, e.g. SBIN-EQ.",
        lambda f: f"{f.name}-{f.series}",
    )
    add("arrow", ["BSE"], "cash", "{SYMBOL}", "BSE scrip id.", lambda f: f.name)
    add(
        "arrow",
        ["NSE", "BSE", "MCX"],
        "index",
        "{INDEX NAME}",
        "Index name, e.g. Nifty 50 (not tradable).",
        None,
    )
    add(
        "arrow",
        ["NSE", "BSE", "MCX"],
        "future",
        "{NAME}{DD}{MON}{YY}F",
        "Underlying, day, 3-letter month, 2-digit year, F. Exchange NFO, BFO or MCXFO.",
        _arrow_future,
    )
    for kind in ("monthly_option", "weekly_option"):
        add(
            "arrow",
            ["NSE", "BSE", "MCX"] if kind == "monthly_option" else ["NSE", "BSE"],
            kind,
            "{NAME}{DD}{MON}{YY}{C|P}{STRIKE}",
            "Underlying, day, 3-letter month, 2-digit year, C or P, strike (no trailing zeros). Weekly and "
            "monthly look the same.",
            _arrow_option,
        )

    add(
        "nubra",
        ["NSE", "BSE"],
        "cash",
        "{SYMBOL}",
        "Trading symbol (stock_name). Orders use Nubra's refId.",
        lambda f: f.name,
    )
    for kind, (pattern, description, render) in _KITE_FO.items():
        add(
            "nubra",
            ["NSE", "BSE", "MCX"] if kind != "weekly_option" else ["NSE", "BSE"],
            kind,
            pattern,
            "Kite's style: " + description[0].lower() + description[1:] + " Orders use Nubra's refId.",
            render,
        )
    add(
        "kotak",
        ["NSE"],
        "cash",
        "{SYMBOL}-{SERIES}",
        "NSE symbol with its series, e.g. SBIN-EQ (pTrdSymbol). Orders send this trading symbol.",
        lambda f: f"{f.name}-{f.series}",
    )
    add("kotak", ["BSE"], "cash", "{SYMBOL}", "BSE scrip id (pTrdSymbol).", lambda f: f.name)
    for kind, (pattern, description, render) in _KITE_FO.items():
        add(
            "kotak",
            ["NSE", "BSE"],
            kind,
            pattern,
            "Kite's style: " + description[0].lower() + description[1:],
            render,
        )
    add(
        "kotak",
        ["MCX"],
        "future",
        "{NAME}{DD}{MON}{YY}FUT",
        "Underlying, 2-digit day, 3-letter month, 2-digit year, FUT.",
        _angel_future,
    )
    add(
        "kotak",
        ["MCX"],
        "monthly_option",
        "{NAME}{DD}{MON}{YY}{STRIKE}{CE|PE}",
        "Underlying, 2-digit day, 3-letter month, 2-digit year, strike (no trailing zeros), CE or PE.",
        _angel_option,
    )
    return specs


_FORMATS = _build_formats()


def kept_days(data_dir: Path | str) -> list[date]:
    root = instruments_root(data_dir)
    if not root.is_dir():
        return []
    days = []
    for path in root.iterdir():
        if path.is_dir() and _DAY_DIR.fullmatch(path.name) and (path / INSTRUMENTS_FILE).is_file():
            days.append(date.fromisoformat(path.name))
    return sorted(days)


CATALOG_FILE = ".catalog-{digest}.duckdb"
_FOLDER = "<folder>"


def _build_statements(brokers: tuple[str, ...]) -> list[str]:
    columns = [f"i.{c}" for c in INSTRUMENT_COLUMNS]
    joins = []
    for n, broker in enumerate(brokers):
        columns += [f'b{n}.{f} AS "{broker}__{f}"' for f in _BROKER_FIELDS]
        joins.append(f"LEFT JOIN read_parquet('{_FOLDER}/{symbols_file(broker)}') b{n} ON b{n}.key = i.key")
    return [
        f"CREATE TABLE inst AS SELECT {', '.join(columns)} "
        f"FROM read_parquet('{_FOLDER}/{INSTRUMENTS_FILE}') i {' '.join(joins)} "
        "ORDER BY i.segment, i.name, i.expiry NULLS FIRST, i.strike NULLS FIRST, i.instrument_type",
        "CREATE INDEX inst_key ON inst (key)",
        "CREATE INDEX inst_token ON inst (segment, token)",
    ]


def _build(con, folder: Path, statements: list[str]) -> None:
    base = str(folder).replace("'", "''")
    for statement in statements:
        con.execute(statement.replace(_FOLDER, base))


def _open_file(duckdb, folder: Path, statements: list[str]):
    digest = hashlib.sha256(repr((_fingerprint(folder), statements, duckdb.__version__)).encode()).hexdigest()[:16]
    path = folder / CATALOG_FILE.format(digest=digest)
    if not path.is_file():
        partial = folder / f"{path.name}.{os.getpid()}.{threading.get_ident()}.partial"
        partial.unlink(missing_ok=True)
        try:
            con = duckdb.connect(str(partial), config={"threads": 1})
            try:
                _build(con, folder, statements)
            finally:
                con.close()
            os.replace(partial, path)
        finally:
            partial.unlink(missing_ok=True)
            Path(f"{partial}.wal").unlink(missing_ok=True)
        for old in folder.glob(CATALOG_FILE.format(digest="*")):
            if old != path:
                old.unlink(missing_ok=True)
    return duckdb.connect(str(path), read_only=True, config={"threads": 1})


def _fingerprint(folder: Path) -> tuple:
    out = []
    for path in sorted(folder.glob("*.parquet")):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        out.append((path.name, stat.st_mtime_ns, stat.st_size))
    return tuple(out)


def fingerprint(folder: Path) -> tuple:
    return _fingerprint(folder)


class CatalogCache:
    def __init__(self, data_dir: Path | str, keep: int = 3, fingerprint_for: float = FINGERPRINT_FOR):
        self.data_dir = Path(data_dir)
        self.keep = max(1, keep)
        self.fingerprint_for = fingerprint_for
        self._items: OrderedDict[str, tuple[tuple, Catalog]] = OrderedDict()
        self._used: dict[str, float] = {}
        self._prints: dict[Path, tuple[float, int, tuple]] = {}
        self._lock = threading.Lock()
        self._loading: dict[str, threading.Lock] = {}

    def _fingerprint(self, folder: Path) -> tuple:
        now = monotonic()
        try:
            changed = folder.stat().st_mtime_ns
        except OSError:
            changed = -1
        with self._lock:
            known = self._prints.get(folder)
        if known is not None and known[1] == changed and now - known[0] < self.fingerprint_for:
            return known[2]
        found = _fingerprint(folder)
        with self._lock:
            self._prints[folder] = (now, changed, found)
        return found

    def invalidate(self) -> None:
        with self._lock:
            self._prints.clear()

    def folder(self, day: date | None = None) -> Path:
        if day is None:
            folder = current_dir(self.data_dir)
            if folder is None:
                raise NoInstruments(
                    "Instrument lists haven't been downloaded yet. Use Update instruments on the Brokers page."
                )
            return folder
        folder = instruments_root(self.data_dir) / day.isoformat()
        if not (folder / INSTRUMENTS_FILE).is_file():
            days = kept_days(self.data_dir)
            span = f"{days[0].isoformat()} to {days[-1].isoformat()}" if days else "none yet"
            raise DayNotKept(f"No instrument list is kept for {day.isoformat()}. Kept days: {span}.")
        return folder.resolve()

    def get(self, day: date | None = None) -> Catalog:
        folder = self.folder(day)
        name = folder.name
        fingerprint = self._fingerprint(folder)
        with self._lock:
            hit = self._items.get(name)
            if hit is not None and hit[0] == fingerprint:
                self._items.move_to_end(name)
                self._used[name] = monotonic()
                return hit[1]
            loading = self._loading.setdefault(name, threading.Lock())
        with loading:
            with self._lock:
                hit = self._items.get(name)
                if hit is not None and hit[0] == fingerprint:
                    self._used[name] = monotonic()
                    return hit[1]
            catalog = Catalog.open(folder)
            with self._lock:
                self._items[name] = (fingerprint, catalog)
                self._items.move_to_end(name)
                self._used[name] = monotonic()
                current = current_dir(self.data_dir)
                while len(self._items) > self.keep:
                    oldest = next((k for k in self._items if current is None or k != current.name), None)
                    if oldest is None:
                        break
                    del self._items[oldest]
                    self._used.pop(oldest, None)
            return catalog

    def drop_idle(self, idle: float) -> list[str]:
        current = current_dir(self.data_dir)
        now = monotonic()
        with self._lock:
            names = [
                name
                for name in self._items
                if (current is None or name != current.name) and now - self._used.get(name, 0.0) >= idle
            ]
            for name in names:
                del self._items[name]
                self._used.pop(name, None)
        return names

    def warm(self) -> None:
        self.invalidate()
        try:
            self.get().formats()
        except NotFound:
            pass

    def cached_days(self) -> list[str]:
        with self._lock:
            return list(self._items)
