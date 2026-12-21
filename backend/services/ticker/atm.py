from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date

WINDOW = 10
EDGE = 5


@dataclass(frozen=True)
class StraddleChain:
    segment: str
    name: str
    expiry: date
    legs: dict[float, tuple[str | None, str | None]] = field(default_factory=dict)
    spot_key: str | None = None

    @property
    def keys(self) -> set[str]:
        out = {key for pair in self.legs.values() for key in pair if key}
        if self.spot_key:
            out.add(self.spot_key)
        return out


@dataclass(frozen=True)
class Quote:
    price: float
    ts: int


def pick(chain: StraddleChain, last: Mapping[str, Quote]) -> dict | None:
    pairs = []
    for strike, (ce_key, pe_key) in chain.legs.items():
        ce = last.get(ce_key) if ce_key else None
        pe = last.get(pe_key) if pe_key else None
        if ce is not None and pe is not None:
            pairs.append((strike, ce, pe))
    if not pairs:
        return None
    nearest, ce, pe = min(pairs, key=lambda p: (abs(p[1].price - p[2].price), p[0]))
    forward = nearest + ce.price - pe.price
    strike, ce, pe = min(pairs, key=lambda p: (abs(p[0] - forward), p[0]))
    return {
        "strike": strike,
        "ce": ce.price,
        "pe": pe.price,
        "price": round(ce.price + pe.price, 6),
        "forward": round(forward, 6),
        "ts": max(ce.ts, pe.ts),
    }


def centre(chain: StraddleChain, last: Mapping[str, Quote]) -> float | None:
    found = pick(chain, last)
    if found is not None:
        return found["strike"]
    spot = last.get(chain.spot_key) if chain.spot_key else None
    return spot.price if spot is not None else None


def scope(chain: StraddleChain, around: float | None) -> StraddleChain:
    strikes = sorted(chain.legs)
    if len(strikes) <= 2 * WINDOW + 1:
        return chain
    if around is None:
        middle = len(strikes) // 2
    else:
        middle = min(range(len(strikes)), key=lambda n: (abs(strikes[n] - around), strikes[n]))
    low = max(0, min(middle - WINDOW, len(strikes) - 2 * WINDOW - 1))
    return replace(chain, legs={strike: chain.legs[strike] for strike in strikes[low : low + 2 * WINDOW + 1]})


def rescope(chain: StraddleChain, scoped: StraddleChain, strike: float | None) -> StraddleChain:
    if strike is None or strike not in scoped.legs:
        return scoped
    strikes = sorted(scoped.legs)
    place = strikes.index(strike)
    if EDGE <= place < len(strikes) - EDGE:
        return scoped
    moved = scope(chain, strike)
    return scoped if moved.legs.keys() == scoped.legs.keys() else moved
