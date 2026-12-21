from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date

import numpy as np

from ..marketdata.ticks import SEGMENT_CODES, SEGMENT_NAMES, split_key
from ..scheduling.market_calendar import Calendar
from . import rules, straddle
from .expiry import MIN_SECONDS, SECONDS_PER_YEAR, expiry_ms, years
from .values import Greeks

NAN = math.nan
DAY_MS = 86_400_000
IST_OFFSET_MS = 19_800_000
CALL = 1.0
PUT = -1.0
NO_BAR = -1
REFERENCE = -1
UNKNOWN = -2
GREEK_NAMES = ("iv", "delta", "gamma", "theta", "vega")
DELTA_OPTIONS = {"call_options": "CE", "put_options": "PE"}

ChainKey = tuple[str, str, date]


def instrument_id(key: str) -> int:
    segment, token = split_key(key)
    return SEGMENT_CODES[segment] << 32 | token


def instrument_key(identifier: int) -> str:
    return f"{SEGMENT_NAMES[identifier >> 32]}:{identifier & 0xFFFFFFFF}"


@dataclass(slots=True, frozen=True)
class ContractRow:
    key: str
    segment: str
    name: str
    kind: str
    expiry: date
    strike: float | None = None
    expires_at: int | None = None
    contract_value: float | None = None


@dataclass(slots=True)
class Chain:
    segment: str
    name: str
    expiry: date
    path: str
    strikes: list[float]
    references: list[int]
    spot: int | None = None
    expiry_at: int | None = None
    forward: float = NAN
    ref_open: float = NAN
    ref_close: float = NAN
    traded: set[float] = field(default_factory=set)
    paired: set[float] = field(default_factory=set)
    carried: straddle.Carried = field(default_factory=straddle.Carried)
    index: int = 0
    cells: dict[float, int] = field(default_factory=dict)

    @property
    def key(self) -> ChainKey:
        return (self.segment, self.name, self.expiry)

    @property
    def model(self) -> int:
        return rules.model_for(self.path)

    def reset(self) -> None:
        self.forward = self.ref_open = self.ref_close = NAN
        self.traded = set()
        self.paired = set()
        self.carried.reset()


@dataclass(slots=True, frozen=True)
class BookState:
    bars: dict[int, tuple[int, float, float]]
    day_index: int | None
    held_ids: np.ndarray
    held_close: np.ndarray
    held_oi: np.ndarray
    chains: dict[ChainKey, tuple[float, float, float, frozenset[float], frozenset[float], straddle.Carried]]


@dataclass(slots=True)
class MinuteGreeks:
    minute: int
    ids: np.ndarray
    price: np.ndarray
    strike: np.ndarray
    flag: np.ndarray
    forward: np.ndarray
    tte: np.ndarray
    model: np.ndarray
    source: np.ndarray
    greeks: Greeks
    straddles: list[straddle.Row] = field(default_factory=list)

    def __len__(self) -> int:
        return int(self.ids.size)

    def keys(self) -> list[str]:
        return [instrument_key(i) for i in self.ids.tolist()]


@dataclass(slots=True)
class Prepared:
    minute: int
    ids: np.ndarray
    price: np.ndarray
    strike: np.ndarray
    flag: np.ndarray
    forward: np.ndarray
    tte: np.ndarray
    model: np.ndarray
    source: np.ndarray
    straddles: list[straddle.Row] = field(default_factory=list)
    paired: list[straddle.Row] = field(default_factory=list)
    legs: tuple[np.ndarray, np.ndarray] | None = None
    nearest: list[straddle.Row] = field(default_factory=list)
    nearest_legs: tuple[np.ndarray, np.ndarray] | None = None
    carried: list[tuple[Chain, int, int, straddle.Row | None]] = field(default_factory=list)

    def __len__(self) -> int:
        return int(self.ids.size)


def _empty_rows() -> dict[str, np.ndarray]:
    return {
        "ids": np.zeros(0, dtype=np.int64),
        "price": np.zeros(0),
        "strike": np.zeros(0),
        "flag": np.zeros(0),
        "forward": np.zeros(0),
        "tte": np.zeros(0),
        "model": np.zeros(0, dtype=np.uint8),
        "source": np.zeros(0, dtype=np.uint8),
    }


def _first_minimum(values: np.ndarray, starts: np.ndarray, segment: np.ndarray) -> np.ndarray:
    lowest = np.minimum.reduceat(values, starts)
    hits = np.flatnonzero(values == lowest[segment])
    first = np.r_[True, segment[hits][1:] != segment[hits][:-1]]
    return hits[first]


def _solve(prepared: Prepared) -> Greeks:
    out = Greeks.empty(len(prepared))
    known = np.isfinite(prepared.forward)
    for model in (rules.MODEL_LBR, rules.MODEL_MCX):
        rows = np.flatnonzero(known & (prepared.model == model))
        if not rows.size:
            continue
        if model == rules.MODEL_MCX:
            from . import mcx as solver
        else:
            from . import engine as solver
        part = solver.calculate(
            prepared.price[rows],
            prepared.forward[rows],
            prepared.strike[rows],
            prepared.tte[rows],
            prepared.flag[rows],
        )
        for name in GREEK_NAMES:
            getattr(out, name)[rows] = getattr(part, name)
    return out


class Book:
    def __init__(
        self,
        contracts: Iterable[ContractRow],
        calendar: Calendar,
        *,
        spots: Mapping[tuple[str, str], str] | None = None,
        strikes: Mapping[ChainKey, Sequence[float]] | None = None,
        day: date | None = None,
    ) -> None:
        self.calendar = calendar
        self.chains: dict[ChainKey, Chain] = {}
        self.bars: dict[int, tuple[int, float, float]] = {}
        self.day_index: int | None = None
        entries: dict[int, tuple[int, float, float]] = {}
        futures: dict[tuple[str, str], list[tuple[date, int]]] = {}
        options: dict[ChainKey, list[tuple[int, float, float]]] = {}
        settles: dict[int, int] = {}
        per_unit: dict[int, float] = {}
        for row in contracts:
            if row.segment not in rules.OPTION_SEGMENTS:
                continue
            delta = row.segment == rules.DELTA_SEGMENT
            if delta and (row.kind not in ("CE", "PE") or row.expires_at is None):
                continue
            identifier = instrument_id(row.key)
            if delta:
                settles[identifier] = int(row.expires_at)
                if row.contract_value:
                    contracts_per_unit = 1 / row.contract_value
                    rounded = round(contracts_per_unit)
                    per_unit[identifier] = (
                        rounded if abs(contracts_per_unit - rounded) < 1e-9 else contracts_per_unit
                    )
            if row.kind == "FUT":
                entries[identifier] = (REFERENCE, NAN, 0.0)
                if day is None or row.expiry >= day:
                    futures.setdefault((row.segment, row.name), []).append((row.expiry, identifier))
            elif row.kind in ("CE", "PE") and row.strike is not None:
                flag = CALL if row.kind == "CE" else PUT
                options.setdefault((row.segment, row.name, row.expiry), []).append(
                    (identifier, float(row.strike), flag)
                )
        for listed in futures.values():
            listed.sort()
        self.chain_list: list[Chain] = []
        cells = 0
        for key, legs in options.items():
            segment, name, expiry = key
            path = rules.path_for(segment, name)
            listed = futures.get((segment, name), [])
            order = rules.reference_order([f[0] for f in listed], expiry, path)
            spot = None
            if path in (rules.PATH_A, rules.PATH_D) and spots and spots.get((segment, name)):
                spot = instrument_id(spots[(segment, name)])
                entries.setdefault(spot, (REFERENCE, NAN, 0.0))
            ladder = strikes.get(key) if strikes else None
            own = sorted({leg[1] for leg in legs})
            chain = Chain(
                segment=segment,
                name=name,
                expiry=expiry,
                path=path,
                strikes=sorted({float(s) for s in ladder} if ladder else own),
                references=[listed[i][1] for i in order],
                spot=spot,
                index=len(self.chain_list),
                cells={strike: cells + at for at, strike in enumerate(own)},
                expiry_at=max(settles[leg[0]] for leg in legs) if path == rules.PATH_D else None,
            )
            cells += len(own)
            self.chains[key] = chain
            self.chain_list.append(chain)
            for identifier, strike, flag in legs:
                entries[identifier] = (chain.index, strike, flag)
        order = sorted(entries)
        self._ids = np.array(order, dtype=np.int64)
        self._chain = np.array([entries[i][0] for i in order], dtype=np.int64)
        self._strike = np.array([entries[i][1] for i in order], dtype=np.float64)
        self._flag = np.array([entries[i][2] for i in order], dtype=np.float64)
        self._cell = np.array(
            [self.chain_list[c].cells[k] if c >= 0 else -1 for c, k, _ in (entries[i] for i in order)],
            dtype=np.int64,
        )
        self._models = np.array([chain.model for chain in self.chain_list], dtype=np.uint8)
        self._nearest = np.array([chain.path == rules.PATH_D for chain in self.chain_list], dtype=bool)
        self._settles = np.array([settles.get(i, -1) for i in order], dtype=np.int64)
        self._delta = np.array([i in settles for i in order], dtype=bool)
        self._per_unit = np.array([per_unit.get(i, 1.0) for i in order], dtype=np.float64)
        self._has_delta = bool(settles)
        self._held_close = np.full(self._ids.size, NAN)
        self._held_oi = np.full(self._ids.size, NAN)
        self._calls = np.full(cells, NAN)
        self._puts = np.full(cells, NAN)
        self._ce = np.full(cells, -1, dtype=np.int64)
        self._pe = np.full(cells, -1, dtype=np.int64)

    @staticmethod
    def catalog_rows(catalog) -> tuple[list[ContractRow], dict[tuple[str, str], str], date]:
        rows = [
            ContractRow(key, segment, name, kind, expiry, None if strike is None else float(strike))
            for key, segment, name, kind, expiry, strike in catalog.derivatives()
        ]
        spots = {
            (segment, name): item.underlying_key
            for (segment, name), item in catalog.underlyings.items()
            if item.underlying_key and rules.path_for(segment, name) == rules.PATH_A
        }
        return rows, spots, catalog.day

    @staticmethod
    def delta_rows(products) -> tuple[list[ContractRow], dict[tuple[str, str], str]]:
        rows = []
        if products is None or rules.DELTA_SEGMENT not in SEGMENT_CODES:
            return rows, {}
        for product in products.products.values():
            if product.underlying not in rules.DELTA_INDEXES or product.contract_type not in DELTA_OPTIONS:
                continue
            if product.strike is None or product.settlement_time is None:
                continue
            rows.append(
                ContractRow(
                    product.key,
                    rules.DELTA_SEGMENT,
                    product.underlying,
                    DELTA_OPTIONS[product.contract_type],
                    product.expiry,
                    float(product.strike),
                    round(product.settlement_time.timestamp() * 1000),
                    float(product.contract_value) if product.contract_value else None,
                )
            )
        rows.sort(key=lambda row: row.key)
        names = {row.name for row in rows}
        spots = {
            (rules.DELTA_SEGMENT, name): key for name, key in rules.DELTA_INDEXES.items() if name in names
        }
        return rows, spots

    @classmethod
    def from_catalog(cls, catalog, calendar: Calendar, **options) -> Book:
        rows, spots, day = cls.catalog_rows(catalog)
        options.setdefault("day", day)
        return cls(rows, calendar, spots=spots, **options)

    @property
    def identifiers(self) -> np.ndarray:
        return self._ids

    def knows(self, identifier: int) -> bool:
        return self._position(identifier) >= 0

    def _position(self, identifier: int) -> int:
        at = int(np.searchsorted(self._ids, identifier))
        return at if at < self._ids.size and int(self._ids[at]) == identifier else -1

    def set_calendar(self, calendar: Calendar) -> None:
        self.calendar = calendar
        for chain in self.chain_list:
            if chain.path != rules.PATH_D:
                chain.expiry_at = None

    def set_bar(self, key: str, open_price: float, close_price: float, minute: int = NO_BAR) -> None:
        self.bars[instrument_id(key)] = (minute, open_price, close_price)

    def chain_of(self, key: str) -> Chain | None:
        at = self._position(instrument_id(key))
        if at < 0 or self._chain[at] < 0:
            return None
        return self.chain_list[int(self._chain[at])]

    def reset(self) -> None:
        self.bars = {}
        self._held_close[:] = NAN
        self._held_oi[:] = NAN
        for chain in self.chain_list:
            chain.reset()

    def state(self) -> BookState:
        held = np.flatnonzero(~np.isnan(self._held_close))
        return BookState(
            dict(self.bars),
            self.day_index,
            self._ids[held],
            self._held_close[held],
            self._held_oi[held],
            {
                chain.key: (
                    chain.forward,
                    chain.ref_open,
                    chain.ref_close,
                    frozenset(chain.traded),
                    frozenset(chain.paired),
                    chain.carried.copy(),
                )
                for chain in self.chain_list
                if chain.traded or chain.forward == chain.forward or chain.ref_close == chain.ref_close
            },
        )

    def restore(self, state: BookState) -> None:
        self.reset()
        self.bars = dict(state.bars)
        self.day_index = state.day_index
        if state.held_ids.size and self._ids.size:
            at = np.minimum(np.searchsorted(self._ids, state.held_ids), self._ids.size - 1)
            hit = (self._ids[at] == state.held_ids) & self._delta[at]
            self._held_close[at[hit]] = state.held_close[hit]
            self._held_oi[at[hit]] = state.held_oi[hit]
        for key, (forward, ref_open, ref_close, traded, paired, carried) in state.chains.items():
            chain = self.chains.get(key)
            if chain is not None:
                chain.forward, chain.ref_open, chain.ref_close = forward, ref_open, ref_close
                chain.traded, chain.paired = set(traded), set(paired)
                chain.carried = carried.copy()

    def adopt(self, previous: Book) -> None:
        self.restore(previous.state())

    def _roll(self, minute: int) -> None:
        index = (minute + IST_OFFSET_MS) // DAY_MS
        if self.day_index is not None and index != self.day_index:
            self.reset()
        self.day_index = index

    def _reference(self, chain: Chain, minute: int) -> tuple[float, float]:
        bars = self.bars
        if chain.path == rules.PATH_C:
            for identifier in chain.references:
                bar = bars.get(identifier)
                if bar is not None:
                    if bar[0] == minute:
                        chain.ref_open, chain.ref_close = bar[1], bar[2]
                    break
            return chain.ref_open, chain.ref_close
        for identifier in chain.references:
            bar = bars.get(identifier)
            if bar is not None:
                return bar[1], bar[2]
        if chain.spot is not None:
            bar = bars.get(chain.spot)
            if bar is not None:
                return bar[1], bar[2]
        return NAN, NAN

    def _quote(self, chain: Chain, strike: float) -> tuple[float, float]:
        cell = chain.cells[strike]
        return float(self._calls[cell]), float(self._puts[cell])

    def _index(self, chain: Chain, minute: int) -> tuple[float, int]:
        bar = self.bars.get(chain.spot) if chain.spot is not None else None
        if bar is None:
            return NAN, rules.SOURCE_NONE
        chain.forward = bar[2]
        return bar[2], rules.SOURCE_INDEX if bar[0] == minute else rules.SOURCE_CARRIED

    def _forward(self, chain: Chain, minute: int, paired: set[float]) -> tuple[float, int]:
        path = chain.path
        if path == rules.PATH_D:
            return self._index(chain, minute)
        ref_open, ref_close = self._reference(chain, minute)
        value, source, anchor = NAN, rules.SOURCE_NONE, ref_close
        if ref_close == ref_close:
            atm = rules.nearest_strike(chain.strikes, ref_close)
            valid = atm in paired
            if valid and path == rules.PATH_A:
                valid = rules.nearest_strike(chain.strikes, ref_open) in paired
            if valid:
                value = rules.parity(path, atm, *self._quote(chain, atm))
                source = rules.SOURCE_PARITY
        elif path == rules.PATH_B:
            if paired:
                quotes = {strike: self._quote(chain, strike) for strike in paired}
                best = min(paired, key=lambda s: (abs(quotes[s][0] - quotes[s][1]), s))
                value = rules.parity(path, best, *quotes[best])
                source = rules.SOURCE_FALLBACK
        elif path == rules.PATH_C and chain.paired:
            ordered = sorted(chain.paired)
            anchor = ordered[len(ordered) // 2]
            if anchor in paired:
                value = rules.parity(path, anchor, *self._quote(chain, anchor))
                source = rules.SOURCE_FALLBACK
        known = chain.forward == chain.forward
        if value != value and not known and paired and anchor == anchor:
            best = min(paired, key=lambda s: (abs(s - anchor), s))
            value = rules.parity(path, best, *self._quote(chain, best))
            source = rules.SOURCE_ALTERNATE
        if value == value:
            chain.forward = value
            return value, source
        if known:
            return chain.forward, rules.SOURCE_CARRIED
        if path == rules.PATH_C and ref_close == ref_close:
            return ref_close, rules.SOURCE_FUTURE
        return NAN, rules.SOURCE_NONE

    def prepare(
        self,
        minute: int,
        ids: Sequence[int] | np.ndarray,
        opens: Sequence[float] | np.ndarray,
        closes: Sequence[float] | np.ndarray,
        volumes: Sequence[float] | np.ndarray | None = None,
        ois: Sequence[float] | np.ndarray | None = None,
    ) -> Prepared:
        self._roll(minute)
        ids = np.asarray(ids, dtype=np.int64).reshape(-1)
        size = ids.size
        opens = np.asarray(opens, dtype=np.float64).reshape(-1) / 100
        closes = np.asarray(closes, dtype=np.float64).reshape(-1) / 100
        volumes = np.full(size, NAN) if volumes is None else np.asarray(volumes, dtype=np.float64)
        ois = np.full(size, NAN) if ois is None else np.asarray(ois, dtype=np.float64)
        if not (opens.size == closes.size == volumes.size == ois.size == size):
            raise ValueError("ids, opens, closes, volumes and ois must have the same length")
        if not size or not self._ids.size:
            return Prepared(minute, **_empty_rows())
        at = np.minimum(np.searchsorted(self._ids, ids), self._ids.size - 1)
        chain = np.where(self._ids[at] == ids, self._chain[at], UNKNOWN)
        references = np.flatnonzero(chain == REFERENCE)
        if references.size:
            bars = self.bars
            for identifier, open_price, close_price in zip(
                ids[references].tolist(),
                opens[references].tolist(),
                closes[references].tolist(),
                strict=True,
            ):
                bars[identifier] = (minute, open_price, close_price)
        if self._has_delta:
            ids, opens, closes, volumes, ois, at, chain = self._hold(
                minute, ids, opens, closes, volumes, ois, at, chain
            )
        rows = np.flatnonzero(chain >= 0)
        if not rows.size:
            return Prepared(minute, **_empty_rows())
        rows = rows[np.argsort(chain[rows], kind="stable")]
        row_chain = chain[rows]
        row_at = at[rows]
        strike = self._strike[row_at]
        flag = self._flag[row_at]
        cell = self._cell[row_at]
        price = closes[rows]
        is_call = flag > 0
        self._calls[cell[is_call]] = price[is_call]
        self._puts[cell[~is_call]] = price[~is_call]
        both = ~np.isnan(self._calls[cell]) & ~np.isnan(self._puts[cell])
        starts = np.flatnonzero(np.r_[True, row_chain[1:] != row_chain[:-1]])
        stops = np.r_[starts[1:], row_chain.size]
        active = row_chain[starts].tolist()
        forwards = np.empty(len(active))
        sources = np.empty(len(active), dtype=np.uint8)
        ttes = np.empty(len(active))
        strike_list = strike.tolist()
        both_list = both.tolist()
        bounds = list(zip(starts.tolist(), stops.tolist(), strict=True))
        try:
            for position, (index, (start, stop)) in enumerate(zip(active, bounds, strict=True)):
                item = self.chain_list[index]
                quoted = strike_list[start:stop]
                item.traded.update(quoted)
                paired = {s for s, b in zip(quoted, both_list[start:stop], strict=True) if b}
                item.paired.update(paired)
                forwards[position], sources[position] = self._forward(item, minute, paired)
                if item.expiry_at is None:
                    item.expiry_at = expiry_ms(self.calendar, item.segment, item.expiry)
                ttes[position] = years(item.expiry_at, minute)
        finally:
            self._calls[cell] = NAN
            self._puts[cell] = NAN
        counts = stops - starts
        tte = np.repeat(ttes, counts)
        if self._has_delta:
            settled = self._delta[row_at]
            if settled.any():
                remaining = (self._settles[row_at[settled]] - minute) / 1000
                tte[settled] = np.where(
                    remaining >= 0, np.maximum(remaining, MIN_SECONDS) / SECONDS_PER_YEAR, NAN
                )
        prepared = Prepared(
            minute=minute,
            ids=ids[rows],
            price=price,
            strike=strike,
            flag=flag,
            forward=np.repeat(forwards, counts),
            tte=tte,
            model=np.repeat(self._models[row_chain[starts]], counts),
            source=np.repeat(sources, counts),
        )
        self._price_straddles(
            prepared, row_chain, cell, opens[rows], volumes[rows], ois[rows], active, bounds, forwards
        )
        return prepared

    def _hold(
        self,
        minute: int,
        ids: np.ndarray,
        opens: np.ndarray,
        closes: np.ndarray,
        volumes: np.ndarray,
        ois: np.ndarray,
        at: np.ndarray,
        chain: np.ndarray,
    ) -> tuple[np.ndarray, ...]:
        mine = np.flatnonzero((chain >= 0) & self._delta[at])
        present = np.zeros(self._ids.size, dtype=bool)
        if mine.size:
            position = at[mine]
            ois = ois.copy()
            ois[mine] = ois[mine] / self._per_unit[position]
            priced = (opens[mine] > 0) & (closes[mine] > 0)
            kept = priced & (~np.isnan(self._held_close[position]) | (volumes[mine] > 0))
            chain[mine[~kept]] = UNKNOWN
            mine, position = mine[kept], position[kept]
            self._held_close[position] = closes[mine]
            interest = ois[mine]
            known = ~np.isnan(interest)
            self._held_oi[position[known]] = interest[known]
            present[position] = True
        fill = np.flatnonzero(
            self._delta & ~present & ~np.isnan(self._held_close) & (self._settles >= minute)
        )
        if not fill.size:
            return ids, opens, closes, volumes, ois, at, chain
        price = self._held_close[fill]
        return (
            np.concatenate((ids, self._ids[fill])),
            np.concatenate((opens, price)),
            np.concatenate((closes, price)),
            np.concatenate((volumes, np.zeros(fill.size))),
            np.concatenate((ois, self._held_oi[fill])),
            np.concatenate((at, fill)),
            np.concatenate((chain, self._chain[fill])),
        )

    def _cell_pairs(
        self, rows: np.ndarray, flag: np.ndarray, cell: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        calls = rows[flag[rows] > 0][::-1]
        puts = rows[flag[rows] <= 0][::-1]
        self._ce[cell[calls]] = calls
        self._pe[cell[puts]] = puts
        try:
            cells = np.flatnonzero((self._ce >= 0) & (self._pe >= 0))
            return self._ce[cells], self._pe[cells]
        finally:
            self._ce[cell[calls]] = -1
            self._pe[cell[puts]] = -1

    @staticmethod
    def _groups(group: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        starts = np.flatnonzero(np.r_[True, group[1:] != group[:-1]])
        return starts, np.repeat(np.arange(starts.size), np.diff(np.r_[starts, group.size]))

    def _pairs(
        self,
        ce: np.ndarray,
        pe: np.ndarray,
        row_chain: np.ndarray,
        strike: np.ndarray,
        price: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        if not ce.size:
            return ce, pe
        starts, segment = self._groups(row_chain[ce])
        initial = _first_minimum(np.abs(price[ce] - price[pe]), starts, segment)
        forward = strike[ce[initial]] + price[ce[initial]] - price[pe[initial]]
        pick = _first_minimum(np.abs(strike[ce] - forward[segment]), starts, segment)
        return ce[pick], pe[pick]

    def _nearest_pairs(
        self,
        ce: np.ndarray,
        pe: np.ndarray,
        row_chain: np.ndarray,
        strike: np.ndarray,
        forward: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        distance = np.abs(strike[ce] - forward[ce])
        known = ~np.isnan(distance)
        ce, pe, distance = ce[known], pe[known], distance[known]
        if not ce.size:
            return ce, pe
        starts, segment = self._groups(row_chain[ce])
        pick = _first_minimum(distance, starts, segment)
        return ce[pick], pe[pick]

    def _price_straddles(
        self,
        prepared: Prepared,
        row_chain: np.ndarray,
        cell: np.ndarray,
        opens: np.ndarray,
        volume: np.ndarray,
        oi: np.ndarray,
        active: list[int],
        bounds: list[tuple[int, int]],
        forwards: np.ndarray,
    ) -> None:
        minute = prepared.minute
        lbr = prepared.model == rules.MODEL_LBR
        nearest = self._nearest[row_chain]
        if lbr.any() or nearest.any():
            ce, pe = self._cell_pairs(np.flatnonzero(lbr | nearest), prepared.flag, cell)
            by_index = self._nearest[row_chain[ce]]
            ce_lbr, pe_lbr = self._pairs(
                ce[~by_index], pe[~by_index], row_chain, prepared.strike, prepared.price
            )
            if lbr.any():
                prepared.paired.extend(
                    self._parity_rows(minute, ce_lbr, pe_lbr, row_chain, prepared, volume, oi)
                )
                prepared.legs = (ce_lbr, pe_lbr)
            if nearest.any():
                ce_d, pe_d = self._nearest_pairs(
                    ce[by_index], pe[by_index], row_chain, prepared.strike, prepared.forward
                )
                prepared.nearest.extend(
                    self._nearest_rows(minute, ce_d, pe_d, row_chain, prepared, opens, volume, oi)
                )
                prepared.nearest_legs = (ce_d, pe_d)
        for position, (index, (start, stop)) in enumerate(zip(active, bounds, strict=True)):
            chain = self.chain_list[index]
            if chain.path != rules.PATH_C:
                continue
            found = chain.carried.update_prices(
                prepared.strike[start:stop].tolist(),
                (prepared.flag[start:stop] == CALL).tolist(),
                prepared.price[start:stop].tolist(),
                volume[start:stop].tolist(),
                oi[start:stop].tolist(),
                float(forwards[position]),
            )
            row = None
            if found is not None:
                row = straddle.Row(chain.segment, chain.name, chain.expiry, minute, *found, NAN)
            prepared.carried.append((chain, start, stop, row))
        rows = [
            *prepared.paired,
            *prepared.nearest,
            *(row for _, _, _, row in prepared.carried if row is not None),
        ]
        rows.sort(key=lambda row: (row.segment, row.name, row.expiry))
        prepared.straddles = rows

    def _parity_rows(
        self,
        minute: int,
        ce: np.ndarray,
        pe: np.ndarray,
        row_chain: np.ndarray,
        prepared: Prepared,
        volume: np.ndarray,
        oi: np.ndarray,
    ) -> list[straddle.Row]:
        out = []
        price = prepared.price[ce] + prepared.price[pe]
        for index, strike, value, volume_sum, oi_sum in zip(
            row_chain[ce].tolist(),
            prepared.strike[ce].tolist(),
            price.tolist(),
            straddle.leg_sum(volume, ce, pe).tolist(),
            straddle.leg_sum(oi, ce, pe).tolist(),
            strict=True,
        ):
            chain = self.chain_list[index]
            out.append(
                straddle.Row(
                    chain.segment, chain.name, chain.expiry, minute, strike, value, volume_sum, oi_sum, NAN
                )
            )
        return out

    def _nearest_rows(
        self,
        minute: int,
        ce: np.ndarray,
        pe: np.ndarray,
        row_chain: np.ndarray,
        prepared: Prepared,
        opens: np.ndarray,
        volume: np.ndarray,
        oi: np.ndarray,
    ) -> list[straddle.Row]:
        out = []
        found = straddle.nearest_values(
            prepared.strike[ce], opens[ce], prepared.price[ce], opens[pe], prepared.price[pe]
        )
        for index, strike, close, opening, high, low, total, interest, synthetic_open, synthetic in zip(
            row_chain[ce].tolist(),
            prepared.strike[ce].tolist(),
            found["close"].tolist(),
            found["open"].tolist(),
            found["high"].tolist(),
            found["low"].tolist(),
            (volume[ce] + volume[pe]).tolist(),
            (oi[ce] + oi[pe]).tolist(),
            found["synthetic_open"].tolist(),
            found["synthetic_close"].tolist(),
            strict=True,
        ):
            chain = self.chain_list[index]
            out.append(
                straddle.Row(
                    chain.segment,
                    chain.name,
                    chain.expiry,
                    minute,
                    strike,
                    close,
                    total,
                    interest,
                    NAN,
                    opening,
                    high,
                    low,
                    synthetic_open,
                    synthetic,
                )
            )
        return out

    def solve(self, prepared: Prepared) -> MinuteGreeks:
        greeks = _solve(prepared)
        rows: list[straddle.Row] = []
        if prepared.legs is not None:
            ivs = straddle.pair_iv(greeks.iv, *prepared.legs).tolist()
            rows.extend(replace(row, iv=iv) for row, iv in zip(prepared.paired, ivs, strict=True))
        if prepared.nearest_legs is not None:
            ivs = straddle.mean_iv(greeks.iv, *prepared.nearest_legs).tolist()
            rows.extend(replace(row, iv=iv) for row, iv in zip(prepared.nearest, ivs, strict=True))
        for chain, start, stop, row in prepared.carried:
            iv = chain.carried.update_ivs(
                prepared.strike[start:stop].tolist(),
                (prepared.flag[start:stop] == CALL).tolist(),
                greeks.iv[start:stop].tolist(),
            )
            if row is not None:
                rows.append(replace(row, iv=iv))
        rows.sort(key=lambda row: (row.segment, row.name, row.expiry))
        return MinuteGreeks(
            minute=prepared.minute,
            ids=prepared.ids,
            price=prepared.price,
            strike=prepared.strike,
            flag=prepared.flag,
            forward=prepared.forward,
            tte=prepared.tte,
            model=prepared.model,
            source=prepared.source,
            greeks=greeks,
            straddles=rows,
        )

    def process(
        self,
        minute: int,
        ids: Sequence[int] | np.ndarray,
        opens: Sequence[float] | np.ndarray,
        closes: Sequence[float] | np.ndarray,
        volumes: Sequence[float] | np.ndarray | None = None,
        ois: Sequence[float] | np.ndarray | None = None,
    ) -> MinuteGreeks:
        return self.solve(self.prepare(minute, ids, opens, closes, volumes, ois))

    def process_candles(self, minute: int, candles: Iterable) -> MinuteGreeks:
        ids, opens, closes, volumes, ois = [], [], [], [], []
        for candle in candles:
            ids.append(instrument_id(candle.key))
            opens.append(candle.open)
            closes.append(candle.close)
            volumes.append(float(candle.volume))
            ois.append(NAN if candle.oi is None else float(candle.oi))
        return self.process(minute, ids, opens, closes, volumes, ois)

    def status(self) -> dict[str, int]:
        return {
            "contracts": int(self._ids.size),
            "chains": len(self.chains),
            "with_forward": sum(1 for c in self.chain_list if c.forward == c.forward),
        }
