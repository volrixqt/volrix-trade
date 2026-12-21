from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np

CALL = 1.0
PRICE_PLACES = 6


def _zero(values: np.ndarray) -> np.ndarray:
    return np.where(np.isnan(values), 0.0, values)


def leg_sum(values: np.ndarray, ce: np.ndarray, pe: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    return _zero(values[ce]) + _zero(values[pe])


def pair_iv(iv: np.ndarray, ce: np.ndarray, pe: np.ndarray) -> np.ndarray:
    return leg_sum(iv, ce, pe) / 2


def mean_iv(iv: np.ndarray, ce: np.ndarray, pe: np.ndarray) -> np.ndarray:
    iv = np.asarray(iv, dtype=np.float64)
    return (iv[ce] + iv[pe]) / 2.0


def nearest_values(
    strike: np.ndarray, ce_open: np.ndarray, ce_close: np.ndarray, pe_open: np.ndarray, pe_close: np.ndarray
) -> dict[str, np.ndarray]:
    opening = ce_open + pe_open
    closing = ce_close + pe_close
    synthetic_open = strike + ce_open - pe_open
    synthetic_close = strike + ce_close - pe_close
    return {
        "open": opening,
        "high": np.maximum(opening, closing),
        "low": np.minimum(opening, closing),
        "close": closing,
        "synthetic_open": synthetic_open,
        "synthetic_close": synthetic_close,
    }


def _nearest(ladder: np.ndarray, value: np.ndarray) -> np.ndarray:
    out = np.full(value.shape, np.nan)
    known = ~np.isnan(value)
    if not ladder.size or not known.any():
        return out
    price = value[known]
    at = np.searchsorted(ladder, price, side="left")
    below = ladder[np.clip(at - 1, 0, ladder.size - 1)]
    above = ladder[np.clip(at, 0, ladder.size - 1)]
    out[known] = np.where(np.abs(price - below) <= np.abs(price - above), below, above)
    return out


@dataclass(slots=True, frozen=True)
class Row:
    segment: str
    name: str
    expiry: date
    minute: int
    strike: float
    price: float
    volume: float
    oi: float
    iv: float
    open: float = math.nan
    high: float = math.nan
    low: float = math.nan
    synthetic_open: float = math.nan
    synthetic_close: float = math.nan

    def to_dict(self) -> dict:
        def number(value: float, places: int | None = None) -> float | None:
            if value != value:
                return None
            return float(value) if places is None else round(float(value), places)

        price = number(self.price, PRICE_PLACES)
        out = {
            "segment": self.segment,
            "name": self.name,
            "expiry": self.expiry.isoformat(),
            "minute": int(self.minute),
            "strike": number(self.strike, PRICE_PLACES),
            "open": price if self.open != self.open else number(self.open, PRICE_PLACES),
            "high": price if self.high != self.high else number(self.high, PRICE_PLACES),
            "low": price if self.low != self.low else number(self.low, PRICE_PLACES),
            "close": price,
            "volume": number(self.volume),
            "oi": number(self.oi),
            "iv": number(self.iv),
        }
        if self.synthetic_close == self.synthetic_close:
            opening = number(self.synthetic_open, PRICE_PLACES)
            closing = number(self.synthetic_close, PRICE_PLACES)
            known = [v for v in (opening, closing) if v is not None]
            out["synthetic"] = {"open": opening, "high": max(known), "low": min(known), "close": closing}
        return out

    @classmethod
    def from_dict(cls, item: dict) -> Row:
        def number(value) -> float:
            return math.nan if value is None else float(value)

        close = number(item.get("close"))
        synthetic = item.get("synthetic") or {}

        def own(name: str) -> float:
            value = number(item.get(name))
            return math.nan if value == close else value

        return cls(
            str(item["segment"]),
            str(item["name"]),
            date.fromisoformat(str(item["expiry"])),
            int(item["minute"]),
            number(item.get("strike")),
            close,
            number(item.get("volume")),
            number(item.get("oi")),
            number(item.get("iv")),
            own("open"),
            own("high"),
            own("low"),
            number(synthetic.get("open")),
            number(synthetic.get("close")),
        )


@dataclass(slots=True)
class Carried:
    legs: dict[tuple[float, bool], list[float]] = field(default_factory=dict)
    calls: set[float] = field(default_factory=set)
    puts: set[float] = field(default_factory=set)
    forward: float = math.nan
    atm: float = math.nan

    def reset(self) -> None:
        self.legs = {}
        self.calls = set()
        self.puts = set()
        self.forward = math.nan
        self.atm = math.nan

    def copy(self) -> Carried:
        return Carried(
            {k: list(v) for k, v in self.legs.items()},
            set(self.calls),
            set(self.puts),
            self.forward,
            self.atm,
        )

    def update_prices(
        self,
        strikes: list[float],
        calls: list[bool],
        closes: list[float],
        volumes: list[float],
        ois: list[float],
        forward: float,
    ) -> tuple[float, float, float, float] | None:
        self.atm = math.nan
        volumes_now: dict[tuple[float, bool], float] = {}
        for strike, call, close, volume, oi in zip(strikes, calls, closes, volumes, ois, strict=True):
            leg = self.legs.setdefault((strike, call), [math.nan, math.nan, math.nan])
            if close == close:
                leg[0] = close
            if oi == oi:
                leg[2] = oi
            volumes_now[(strike, call)] = volume
            (self.calls if call else self.puts).add(strike)
        if forward == forward:
            self.forward = forward
        paired = self.calls & self.puts
        ladder = sorted(paired or (self.calls | self.puts))
        if not ladder:
            return None
        if self.forward == self.forward:
            atm = float(_nearest(np.array(ladder), np.array([self.forward]))[0])
        else:
            atm = ladder[len(ladder) // 2]
        ce, pe = self.legs.get((atm, True)), self.legs.get((atm, False))
        if ce is None or pe is None:
            return None
        price = ce[0] + pe[0]
        if price != price:
            return None
        self.atm = atm
        volume = volumes_now.get((atm, True), 0.0) + volumes_now.get((atm, False), 0.0)
        return atm, price, volume, ce[2] + pe[2]

    def update_ivs(self, strikes: list[float], calls: list[bool], ivs: list[float]) -> float:
        for strike, call, iv in zip(strikes, calls, ivs, strict=True):
            if iv == iv:
                self.legs[(strike, call)][1] = iv
        if self.atm != self.atm:
            return math.nan
        return self.legs[(self.atm, True)][1] + self.legs[(self.atm, False)][1]
