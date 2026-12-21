from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from brokers.shared.capabilities import INDEX_CODES
from brokers.shared.quotes import QuoteItem

from ..catalog.delta_products import SEGMENT as DELTA_SEGMENT
from ..catalog.delta_products import DeltaProducts
from ..catalog.instrument_catalog import Catalog, ExpiryInfo, NotFound, Underlying, nearest_strike
from ..catalog.instruments import Instrument
from ..greeks.rules import path_for, reference_future
from . import delta
from .delta import DELTA_CRYPTO

INDEX_OPTIONS = "index_options"
INDEX_FUTURES = "index_futures"
STOCK_FO = "stock_fo"
CASH_EQUITY = "cash_equity"
COMMODITIES = "commodities"
KINDS = (INDEX_OPTIONS, INDEX_FUTURES, STOCK_FO, CASH_EQUITY, COMMODITIES, DELTA_CRYPTO)
KIND_NAMES = {
    INDEX_OPTIONS: "Index options",
    INDEX_FUTURES: "Index futures",
    STOCK_FO: "Stock F&O",
    CASH_EQUITY: "Cash equity",
    COMMODITIES: "Commodities",
    DELTA_CRYPTO: "Crypto (Delta)",
}

INDEX_UNDERLYINGS = {
    "NIFTY": "NSE_FO",
    "BANKNIFTY": "NSE_FO",
    "FINNIFTY": "NSE_FO",
    "MIDCPNIFTY": "NSE_FO",
    "NIFTYNXT50": "NSE_FO",
    "SENSEX": "BSE_FO",
    "BANKEX": "BSE_FO",
}
COMMODITY_UNDERLYINGS = {
    name: "MCX_FO"
    for name in ("GOLD", "GOLDM", "SILVER", "SILVERM", "CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI")
}

NEAREST = "nearest"
MONTHLY = "monthly"
NEXT_MONTHLY = "next_monthly"
NEAREST_PLUS_MONTHLY = "nearest_plus_monthly"
NEAREST_AND_MONTHLY = "nearest_and_monthly"
RULES = (NEAREST, MONTHLY, NEXT_MONTHLY, NEAREST_PLUS_MONTHLY, NEAREST_AND_MONTHLY)
MAX_EXPIRIES = 12
DEFAULT_STRIKES = 20
MAX_STRIKES = 100
SAMPLE_MISSING = 8
ALWAYS_ON = (
    ("NSE_INDEX", "INDIA VIX"),
    ("NSE_EQ", "NIFTYBEES"),
    ("NSE_EQ", "BANKBEES"),
    ("NSE_EQ", "GOLDBEES"),
    ("NSE_EQ", "SILVERBEES"),
    ("NSE_EQ", "MON100"),
)


class SelectionInvalid(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class ExpiryRule:
    rule: str = NEAREST
    count: int = 1
    monthly: int = 0
    weekly: int = 0

    def check(self, field: str) -> ExpiryRule:
        if self.rule not in RULES:
            raise SelectionInvalid(field, f"Use one of {', '.join(RULES)}.")
        if self.rule == NEAREST_AND_MONTHLY:
            if not all(0 <= n <= MAX_EXPIRIES for n in (self.count, self.weekly, self.monthly)):
                raise SelectionInvalid(field, f"Choose between 0 and {MAX_EXPIRIES} expiries of each.")
            if self.count + self.weekly + self.monthly == 0:
                raise SelectionInvalid(field, "Choose at least one expiry.")
            return self
        if not 1 <= self.count <= MAX_EXPIRIES:
            raise SelectionInvalid(field, f"Choose between 1 and {MAX_EXPIRIES} expiries.")
        return ExpiryRule(self.rule, self.count)

    def pick(
        self,
        expiries: Sequence[ExpiryInfo],
        today: date,
        weekly: Callable[[ExpiryInfo], bool] | None = None,
    ) -> list[ExpiryInfo]:
        live = sorted((e for e in expiries if e.expiry >= today), key=lambda e: e.expiry)
        monthly = [e for e in live if e.monthly]
        if self.rule == NEAREST:
            return live[: self.count]
        if self.rule == MONTHLY:
            return monthly[: self.count]
        if self.rule == NEXT_MONTHLY:
            return monthly[1:2]
        months = self.monthly if self.rule == NEAREST_AND_MONTHLY else 1
        weeks = (
            [e for e in live if weekly is None or weekly(e)][: self.weekly]
            if self.rule == NEAREST_AND_MONTHLY
            else []
        )
        chosen = {e.expiry: e for e in live[: self.count] + weeks + monthly[:months]}
        return [chosen[d] for d in sorted(chosen)]

    def describe(self, daily: bool = False) -> str:
        if self.rule == NEAREST:
            return "Nearest expiry" if self.count == 1 else f"Nearest {self.count} expiries"
        if self.rule == MONTHLY:
            return "Current monthly" if self.count == 1 else f"Nearest {self.count} monthlies"
        if self.rule == NEXT_MONTHLY:
            return "Next monthly"
        if self.rule == NEAREST_AND_MONTHLY:
            near = "D" if daily else "W"
            picks = ((near, self.count), ("W", self.weekly if daily else 0), ("M", self.monthly))
            return " + ".join(f"{p}1–{p}{n}" if n > 1 else f"{p}1" for p, n in picks if n)
        return f"Nearest {self.count} + current monthly"


OPTION_DEFAULT = ExpiryRule(NEAREST, 2)
FUTURE_DEFAULT = ExpiryRule(NEAREST, 1)


@dataclass(frozen=True)
class Selection:
    id: int | None
    name: str
    kind: str
    underlyings: tuple[str, ...] = ()
    all_underlyings: bool = False
    universes: tuple[str, ...] = ()
    include_options: bool = False
    option_expiry: ExpiryRule = OPTION_DEFAULT
    include_futures: bool = False
    future_expiry: ExpiryRule = FUTURE_DEFAULT
    strikes: int = DEFAULT_STRIKES
    all_strikes: bool = False
    include_underlying: bool = True
    accounts: tuple[int, ...] = ()
    backup: int | None = None
    enabled: bool = True
    hot_backup: bool = False

    @property
    def label(self) -> str:
        return self.name or KIND_NAMES.get(self.kind, self.kind)


def normalise(selection: Selection) -> Selection:
    kind = selection.kind
    if kind not in KINDS:
        raise SelectionInvalid("kind", f"Use one of {', '.join(KINDS)}.")
    names = tuple(dict.fromkeys(n.strip().upper() for n in selection.underlyings if n and n.strip()))
    options, futures = selection.include_options, selection.include_futures
    all_underlyings = selection.all_underlyings and kind == STOCK_FO
    if kind == INDEX_OPTIONS:
        options = True
    elif kind == INDEX_FUTURES:
        options, futures = False, True
    elif kind == CASH_EQUITY:
        options, futures, names = False, False, ()
    if kind in (INDEX_OPTIONS, INDEX_FUTURES):
        unknown = [n for n in names if n not in INDEX_UNDERLYINGS]
        if unknown:
            raise SelectionInvalid(
                "underlyings", f"{', '.join(unknown)} isn't one of {', '.join(INDEX_UNDERLYINGS)}."
            )
    if kind == COMMODITIES:
        unknown = [n for n in names if n not in COMMODITY_UNDERLYINGS]
        if unknown:
            raise SelectionInvalid(
                "underlyings", f"{', '.join(unknown)} isn't one of {', '.join(COMMODITY_UNDERLYINGS)}."
            )
    if kind == DELTA_CRYPTO:
        unknown = [n for n in names if n not in delta.UNDERLYINGS]
        if unknown:
            raise SelectionInvalid(
                "underlyings", f"{', '.join(unknown)} isn't one of {', '.join(delta.UNDERLYINGS)}."
            )
        if not options and not futures:
            raise SelectionInvalid("include_options", "Stream the perpetual, options or both.")
        if options and selection.option_expiry.rule not in (NEAREST, NEAREST_AND_MONTHLY):
            raise SelectionInvalid(
                "option_expiry", "Delta options roll by daily, weekly and monthly expiries only."
            )
    if kind != CASH_EQUITY and not names and not all_underlyings:
        raise SelectionInvalid("underlyings", "Choose at least one underlying.")
    universes = tuple(dict.fromkeys(u.strip() for u in selection.universes if u and u.strip()))
    if kind == CASH_EQUITY and not universes:
        raise SelectionInvalid("universes", "Choose at least one stock list.")
    if kind in (STOCK_FO, COMMODITIES, DELTA_CRYPTO) and not options and not futures:
        raise SelectionInvalid("include_options", "Stream options, futures or both.")
    if not 0 <= selection.strikes <= MAX_STRIKES:
        raise SelectionInvalid("strikes", f"Use 0 to {MAX_STRIKES} strikes on each side of the ATM.")
    accounts = tuple(dict.fromkeys(selection.accounts))
    if selection.backup is not None and selection.backup in accounts:
        raise SelectionInvalid("backup", "The backup account must be different from the streaming accounts.")
    return Selection(
        id=selection.id,
        name=" ".join(selection.name.split())[:80],
        kind=kind,
        underlyings=() if all_underlyings else names,
        all_underlyings=all_underlyings,
        universes=universes if kind == CASH_EQUITY else (),
        include_options=options,
        option_expiry=selection.option_expiry.check("option_expiry"),
        include_futures=futures,
        future_expiry=selection.future_expiry.check("future_expiry"),
        strikes=selection.strikes,
        all_strikes=selection.all_strikes and options,
        include_underlying=selection.include_underlying,
        accounts=accounts,
        backup=selection.backup,
        enabled=selection.enabled,
        hot_backup=selection.hot_backup and selection.backup is not None,
    )


@dataclass(frozen=True)
class Universe:
    key: str
    name: str
    symbols: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class Reference:
    underlying: str
    segment: str
    key: str
    expiry: date | None = None


@dataclass
class ExpiryResult:
    expiry: date
    monthly: bool
    reference: str | None = None
    price: Decimal | None = None
    atm: Decimal | None = None
    strikes: int = 0
    below: int = 0
    above: int = 0
    instruments: int = 0
    estimated: bool = False


@dataclass
class UnderlyingResult:
    name: str
    segment: str
    reference: str | None = None
    price: Decimal | None = None
    expiries: list[ExpiryResult] = field(default_factory=list)
    futures: list[date] = field(default_factory=list)
    greeks_futures: list[date] = field(default_factory=list)
    instruments: int = 0
    estimated: bool = False
    perpetual: str | None = None


@dataclass
class Resolved:
    selection: Selection
    keys: list[str] = field(default_factory=list)
    greeks_keys: list[str] = field(default_factory=list)
    listed: int = 0
    instruments: dict[str, Instrument] = field(default_factory=dict)
    underlyings: list[UnderlyingResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    refresh_at: datetime | None = None

    @property
    def duplicates(self) -> int:
        return self.listed - len(self.keys)

    @property
    def estimated(self) -> bool:
        return any(u.estimated for u in self.underlyings)

    def add(self, instrument: Instrument | None) -> None:
        if instrument is None:
            return
        self.listed += 1
        if instrument.key not in self.instruments:
            self.instruments[instrument.key] = instrument
            self.keys.append(instrument.key)


@dataclass
class _Target:
    name: str
    segment: str
    item: Underlying
    spot: str | None
    options: list[ExpiryInfo]
    futures: list[ExpiryInfo]
    references: dict[date, str | None]


def stock_fo_names(catalog: Catalog) -> list[str]:
    return sorted(
        name
        for (segment, name), item in catalog.underlyings.items()
        if segment == "NSE_FO"
        and item.underlying_key
        and item.underlying_key.startswith("NSE_EQ:")
        and not name.upper().endswith("NSETEST")
    )


def allowed_underlyings(catalog: Catalog, kind: str) -> list[Underlying]:
    if kind in (INDEX_OPTIONS, INDEX_FUTURES):
        table = INDEX_UNDERLYINGS
    elif kind == COMMODITIES:
        table = COMMODITY_UNDERLYINGS
    elif kind == STOCK_FO:
        table = dict.fromkeys(stock_fo_names(catalog), "NSE_FO")
    else:
        return []
    return [
        catalog.underlyings[(seg, name)] for name, seg in table.items() if (seg, name) in catalog.underlyings
    ]


def cash_key(catalog: Catalog, symbol: str, segment: str = "NSE_EQ") -> str | None:
    name = catalog._names.get(segment, {}).get(symbol.strip().upper())
    if name is None:
        return None
    item = catalog.underlyings.get((segment, name))
    if item is None:
        return None
    return item.key or item.underlying_key


def always_on_instruments(catalog: Catalog) -> list[Instrument]:
    out: dict[str, Instrument] = {}
    for segment, name in ALWAYS_ON:
        try:
            instrument = catalog.resolve_symbol(name, segment)
        except NotFound:
            continue
        if instrument.name.upper() == name:
            out.setdefault(instrument.key, instrument)
    return list(out.values())


class Resolver:
    def __init__(
        self,
        catalog: Catalog,
        today: date | None = None,
        trading_days: Mapping[str, date] | None = None,
        delta_products: DeltaProducts | None = None,
        now: datetime | None = None,
        keep: Iterable[str] = (),
    ):
        self.catalog = catalog
        self.today = today or catalog.day
        self.trading_days = dict(trading_days or {})
        self.delta = delta_products
        self.keep = frozenset(keep)
        self.now = now or datetime.now(UTC)
        self._futures: dict[tuple[str, str], list[Instrument]] = {}

    def day_for(self, segment: str) -> date:
        return self.trading_days.get(segment, self.today)

    def _segment(self, kind: str, name: str) -> str:
        if kind in (INDEX_OPTIONS, INDEX_FUTURES):
            return INDEX_UNDERLYINGS[name]
        if kind == COMMODITIES:
            return COMMODITY_UNDERLYINGS[name]
        return "NSE_FO"

    def _names(self, selection: Selection) -> list[str]:
        if selection.kind == STOCK_FO and selection.all_underlyings:
            return stock_fo_names(self.catalog)
        return list(selection.underlyings)

    def _targets(self, selection: Selection, errors: list[str] | None = None) -> list[_Target]:
        targets = []
        for name in self._names(selection):
            segment = self._segment(selection.kind, name)
            item = self.catalog.underlyings.get((segment, name))
            if item is None:
                if errors is not None:
                    errors.append(f"{name} has no contracts in {segment} on {self.catalog.day.isoformat()}.")
                continue
            day = self.day_for(segment)
            options = (
                selection.option_expiry.pick(item.expiries.get("OPT", []), day)
                if selection.include_options
                else []
            )
            futures = (
                selection.future_expiry.pick(item.expiries.get("FUT", []), day)
                if selection.include_futures
                else []
            )
            if errors is not None:
                if selection.include_options and not options:
                    errors.append(f"{name}: no option expiry matches “{selection.option_expiry.describe()}”.")
                if selection.include_futures and not futures:
                    errors.append(
                        f"{name}: no futures expiry matches “{selection.future_expiry.describe()}”."
                    )
            references: dict[date, str | None] = {}
            if segment == "MCX_FO":
                for info in options:
                    future = self._related_future(segment, name, info.expiry)
                    references[info.expiry] = future.key if future else None
            else:
                for info in options:
                    references[info.expiry] = item.underlying_key
            targets.append(_Target(name, segment, item, item.underlying_key, options, futures, references))
        return targets

    def _futures_of(self, segment: str, name: str) -> list[Instrument]:
        if (segment, name) not in self._futures:
            rows = self.catalog.contracts(segment, [name], types=("FUT",))
            day = self.day_for(segment)
            self._futures[(segment, name)] = [r for r in rows if r.expiry and r.expiry >= day]
        return self._futures[(segment, name)]

    def _load_futures(self, targets: list[_Target]) -> None:
        missing: dict[str, list[str]] = {}
        for target in targets:
            if target.options and (target.segment, target.name) not in self._futures:
                missing.setdefault(target.segment, []).append(target.name)
        for segment, names in missing.items():
            day = self.day_for(segment)
            found: dict[str, list[Instrument]] = {name: [] for name in names}
            for row in self.catalog.contracts(segment, names, types=("FUT",)):
                if row.expiry and row.expiry >= day:
                    found[row.name].append(row)
            for name, rows in found.items():
                self._futures[(segment, name)] = rows

    def _related_future(self, segment: str, name: str, expiry: date | None) -> Instrument | None:
        futures = self._futures_of(segment, name)
        if not futures:
            return None
        if expiry is None:
            return futures[0]
        return futures[reference_future([f.expiry for f in futures], expiry, path_for(segment, name))]

    def references(self, selections: Iterable[Selection]) -> list[Reference]:
        out: dict[str, Reference] = {}
        for selection in selections:
            if not selection.include_options or selection.kind == DELTA_CRYPTO:
                continue
            for target in self._targets(selection):
                for expiry, key in target.references.items():
                    if key and key not in out:
                        mcx = target.segment == "MCX_FO"
                        out[key] = Reference(target.name, target.segment, key, expiry if mcx else None)
        return list(out.values())

    def resolve(
        self,
        selection: Selection,
        prices: Mapping[str, Decimal],
        universes: Mapping[str, Universe] | None = None,
        greeks: bool = False,
        all_strikes: bool = False,
    ) -> Resolved:
        result = Resolved(selection)
        all_strikes = all_strikes or selection.all_strikes
        if selection.kind == CASH_EQUITY:
            self._cash(selection, universes or {}, result)
            return result
        if selection.kind == DELTA_CRYPTO:
            self._delta(selection, prices, result, all_strikes)
            return result
        targets = self._targets(selection, result.errors)
        option_rows = self._option_rows(targets)
        future_rows = self._future_rows(targets)
        if greeks:
            self._load_futures(targets)
        for target in targets:
            under = UnderlyingResult(target.name, target.segment)
            result.underlyings.append(under)
            before = result.listed
            if selection.include_underlying:
                if target.segment == "MCX_FO":
                    keys = [key for key in dict.fromkeys(target.references.values()) if key]
                    if not keys:
                        nearest = target.futures[0].expiry if target.futures else None
                        future = self._related_future(target.segment, target.name, nearest)
                        keys = [future.key] if future else []
                    found = self.catalog.get_many(keys)
                    for key in keys:
                        result.add(found.get(key))
                    under.reference = keys[0] if keys else None
                elif target.spot:
                    under.reference = target.spot
                    result.add(self.catalog.get(target.spot))
            for info in target.options:
                reference = target.references.get(info.expiry)
                price = prices.get(reference) if reference else None
                rows = option_rows.get((target.name, info.expiry), [])
                if all_strikes:
                    outcome = self._every_strike(info, rows, reference, price, result)
                else:
                    outcome = self._window(info, rows, reference, price, selection.strikes, result)
                under.expiries.append(outcome)
                if outcome.estimated:
                    under.estimated = True
                if price is not None and under.price is None:
                    under.price = price
                    under.reference = under.reference or reference
            if under.estimated:
                result.warnings.append(
                    f"{target.name}: no live price, so its strikes are counted around the middle of the chain."
                )
            for info in target.futures:
                under.futures.append(info.expiry)
                for row in future_rows.get((target.name, info.expiry), []):
                    result.add(row)
            if greeks:
                for info in target.options:
                    future = self._related_future(target.segment, target.name, info.expiry)
                    if future is not None and future.key not in result.instruments:
                        result.add(future)
                        result.greeks_keys.append(future.key)
                        under.greeks_futures.append(future.expiry)
            under.instruments = result.listed - before
        return result

    def _delta(
        self, selection: Selection, prices: Mapping[str, Decimal], result: Resolved, all_strikes: bool
    ) -> None:
        products = self.delta
        if products is None:
            result.errors.append("Delta's product list hasn't been downloaded yet. Use Update instruments.")
            return
        for name in selection.underlyings:
            under = UnderlyingResult(name, DELTA_SEGMENT)
            result.underlyings.append(under)
            before = result.listed
            reference = delta.index_key(name)
            if selection.include_underlying or selection.include_options:
                under.reference = reference
                had = reference in result.instruments
                result.add(delta.INDEX_INSTRUMENTS[reference])
                if not selection.include_underlying and not had:
                    result.greeks_keys.append(reference)
            if selection.include_futures:
                perp = delta.perpetual(products, name)
                if perp is None:
                    result.errors.append(f"{name}: Delta lists no perpetual today.")
                else:
                    under.perpetual = perp.symbol
                    result.add(perp.instrument())
            if selection.include_options:
                listed = delta.options(products, name, self.now)
                infos = {}
                for settles, rows in listed.items():
                    expiry = rows[0].expiry or settles.date()
                    strikes = len({p.strike for p in rows})
                    infos[expiry] = (
                        ExpiryInfo(
                            expiry, (expiry - self.today).days, delta.monthly(expiry), True, False, strikes, 1
                        ),
                        settles,
                        rows,
                    )
                picked = selection.option_expiry.pick(
                    [info for info, _, _ in infos.values()], date.min, weekly=lambda e: delta.weekly(e.expiry)
                )
                chains = [infos[info.expiry] for info in picked]
                if not listed:
                    result.errors.append(f"{name}: Delta lists no option expiry after now.")
                price = prices.get(reference)
                for info, settles, rows in chains:
                    instruments = [p.instrument() for p in rows]
                    if all_strikes:
                        outcome = self._every_strike(info, instruments, reference, price, result)
                    else:
                        outcome = self._window(info, instruments, reference, price, selection.strikes, result)
                    under.expiries.append(outcome)
                    under.estimated = under.estimated or outcome.estimated
                    if result.refresh_at is None or settles < result.refresh_at:
                        result.refresh_at = settles
                for _, _, rows in chains:
                    for product in rows:
                        instrument = product.instrument()
                        if instrument.key in self.keep and instrument.key not in result.instruments:
                            result.add(instrument)
                if price is not None:
                    under.price = price
                if under.estimated:
                    result.warnings.append(
                        f"{name}: no live index price, so its strikes are counted around the middle of the chain."
                    )
            under.instruments = result.listed - before

    def _option_rows(self, targets: list[_Target]) -> dict[tuple[str, date], list[Instrument]]:
        out: dict[tuple[str, date], list[Instrument]] = {}
        by_segment: dict[str, tuple[set[str], set[date]]] = {}
        for target in targets:
            if target.options:
                names, days = by_segment.setdefault(target.segment, (set(), set()))
                names.add(target.name)
                days.update(info.expiry for info in target.options)
        for segment, (names, days) in by_segment.items():
            for row in self.catalog.contracts(segment, sorted(names), sorted(days), types=("CE", "PE")):
                out.setdefault((row.name, row.expiry), []).append(row)
        return out

    def _future_rows(self, targets: list[_Target]) -> dict[tuple[str, date], list[Instrument]]:
        out: dict[tuple[str, date], list[Instrument]] = {}
        by_segment: dict[str, tuple[set[str], set[date]]] = {}
        for target in targets:
            if target.futures:
                names, days = by_segment.setdefault(target.segment, (set(), set()))
                names.add(target.name)
                days.update(info.expiry for info in target.futures)
        for segment, (names, days) in by_segment.items():
            for row in self.catalog.contracts(segment, sorted(names), sorted(days), types=("FUT",)):
                out.setdefault((row.name, row.expiry), []).append(row)
        return out

    def _window(
        self,
        info: ExpiryInfo,
        rows: list[Instrument],
        reference: str | None,
        price: Decimal | None,
        strikes: int,
        result: Resolved,
    ) -> ExpiryResult:
        outcome = ExpiryResult(info.expiry, info.monthly, reference, price)
        ladder = sorted({row.strike for row in rows if row.strike is not None})
        if not ladder:
            return outcome
        if price is None:
            outcome.estimated = True
            atm = ladder[(len(ladder) - 1) // 2]
        else:
            atm = nearest_strike(ladder, price)
        index = ladder.index(atm)
        low, high = max(0, index - strikes), min(len(ladder), index + strikes + 1)
        window = set(ladder[low:high])
        outcome.atm = atm
        outcome.strikes = high - low
        outcome.below = index - low
        outcome.above = high - index - 1
        before = result.listed
        keep = self.keep
        for row in sorted(rows, key=lambda r: (r.strike, r.instrument_type)):
            if row.strike in window or row.key in keep:
                result.add(row)
        outcome.instruments = result.listed - before
        return outcome

    def _every_strike(
        self,
        info: ExpiryInfo,
        rows: list[Instrument],
        reference: str | None,
        price: Decimal | None,
        result: Resolved,
    ) -> ExpiryResult:
        outcome = ExpiryResult(info.expiry, info.monthly, reference, price)
        ladder = sorted({row.strike for row in rows if row.strike is not None})
        if not ladder:
            return outcome
        outcome.strikes = len(ladder)
        if price is not None:
            outcome.atm = nearest_strike(ladder, price)
            outcome.below = ladder.index(outcome.atm)
            outcome.above = len(ladder) - outcome.below - 1
        before = result.listed
        for row in sorted(rows, key=lambda r: (r.strike, r.instrument_type)):
            if row.strike is not None:
                result.add(row)
        outcome.instruments = result.listed - before
        return outcome

    def _cash(self, selection: Selection, universes: Mapping[str, Universe], result: Resolved) -> None:
        for code in selection.universes:
            universe = universes.get(code)
            if universe is None:
                result.errors.append(f"The stock list {code} doesn't exist any more.")
                continue
            keys = list(universe.keys)
            missing = []
            for symbol in universe.symbols:
                key = cash_key(self.catalog, symbol)
                if key is None:
                    missing.append(symbol)
                else:
                    keys.append(key)
            found = self.catalog.get_many(keys)
            for key in keys:
                instrument = found.get(key)
                if instrument is None:
                    missing.append(key)
                else:
                    result.add(instrument)
            if missing:
                shown = ", ".join(missing[:SAMPLE_MISSING])
                more = f" and {len(missing) - SAMPLE_MISSING} more" if len(missing) > SAMPLE_MISSING else ""
                result.warnings.append(
                    f"{universe.name}: {len(missing)} symbol(s) aren't in today's NSE list ({shown}{more})."
                )


def available(instrument: Instrument, broker: str) -> bool:
    return broker in instrument.brokers or instrument.key in INDEX_CODES.get(broker, {})


def quote_items(instruments: Iterable[Instrument], broker: str) -> list[QuoteItem]:
    items = []
    for instrument in instruments:
        mapped = instrument.brokers.get(broker)
        code = INDEX_CODES.get(broker, {}).get(instrument.key)
        if code is not None:
            items.append(
                QuoteItem(instrument.key, instrument.segment, instrument.token, None, str(code[2]), code[0])
            )
        elif mapped is not None:
            items.append(
                QuoteItem(
                    instrument.key,
                    instrument.segment,
                    instrument.token,
                    mapped.symbol,
                    mapped.token,
                    mapped.exchange,
                )
            )
    return items
