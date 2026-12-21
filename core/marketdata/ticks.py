from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

SEGMENT_CODES = {
    "NSE_EQ": 1,
    "NSE_FO": 2,
    "BSE_EQ": 3,
    "BSE_FO": 4,
    "MCX_FO": 5,
    "NSE_INDEX": 6,
    "BSE_INDEX": 7,
    "MCX_INDEX": 8,
    "DELTA_FO": 9,
    "DELTA_INDEX": 10,
}
SEGMENT_NAMES = {code: name for name, code in SEGMENT_CODES.items()}

BROKER_CODES = {
    "replay": 0,
    "kite": 1,
    "angelone": 2,
    "fyers": 3,
    "fivepaisa": 4,
    "delta": 5,
    "upstox": 6,
    "kotak": 7,
    "arrow": 8,
    "nubra": 9,
    "pocketful": 10,
}
BROKER_NAMES = {code: name for name, code in BROKER_CODES.items()}

CALENDAR_SEGMENT = {
    "NSE_EQ": "NSE_EQ",
    "NSE_FO": "NSE_FO",
    "BSE_EQ": "BSE_EQ",
    "BSE_FO": "BSE_FO",
    "MCX_FO": "MCX_FO",
    "NSE_INDEX": "NSE_EQ",
    "BSE_INDEX": "BSE_EQ",
    "MCX_INDEX": "MCX_FO",
    "DELTA_FO": "DELTA_FO",
    "DELTA_INDEX": "DELTA_FO",
}

EXCHANGES = ("NSE", "BSE", "MCX", "DELTA")
SEGMENT_EXCHANGE = {
    "NSE_EQ": "NSE",
    "NSE_FO": "NSE",
    "NSE_INDEX": "NSE",
    "BSE_EQ": "BSE",
    "BSE_FO": "BSE",
    "BSE_INDEX": "BSE",
    "MCX_FO": "MCX",
    "MCX_INDEX": "MCX",
    "DELTA_FO": "DELTA",
    "DELTA_INDEX": "DELTA",
}


@lru_cache(maxsize=65536)
def split_key(key: str) -> tuple[str, int]:
    segment, _, token = key.partition(":")
    if segment not in SEGMENT_CODES or not token.isdigit():
        raise ValueError(f"Not an instrument key: {key!r}")
    return segment, int(token)


HISTORY_SOURCE = "hist:"


def source_name(broker: str, account_id: int) -> str:
    return f"{broker}#{account_id}"


@lru_cache(maxsize=256)
def parse_source(source: str) -> tuple[str, int]:
    broker, _, account = source.partition("#")
    return broker, int(account or 0)


def rupees(paise: int | None) -> float | None:
    return None if paise is None else paise / 100


def paise(value: float | int | None) -> int | None:
    return None if value is None else round(value * 100)


@dataclass(slots=True)
class Tick:
    key: str
    ts: int | None
    ltt: int | None
    recv_ts: int
    ltp: int
    ltq: int | None = None
    volume: int | None = None
    atp: int | None = None
    oi: int | None = None
    bid: int | None = None
    ask: int | None = None
    bid_qty: int | None = None
    ask_qty: int | None = None
    source: str = ""
    seq: int | None = field(default=None, compare=False)
    oi_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        out = {
            "key": self.key,
            "ts": self.ts,
            "ltt": self.ltt,
            "recv_ts": self.recv_ts,
            "ltp": rupees(self.ltp),
            "ltq": self.ltq,
            "volume": self.volume,
            "atp": rupees(self.atp),
            "oi": self.oi,
        }
        if self.bid is not None or self.ask is not None:
            out.update(bid=rupees(self.bid), ask=rupees(self.ask), bid_qty=self.bid_qty, ask_qty=self.ask_qty)
        if self.seq is not None:
            out["seq"] = self.seq
        if self.oi_only:
            out["oi_only"] = True
        out["source"] = self.source
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Tick:
        return cls(
            key=data["key"],
            ts=data.get("ts"),
            ltt=data.get("ltt"),
            recv_ts=int(data["recv_ts"]),
            ltp=paise(data["ltp"]),
            ltq=data.get("ltq"),
            volume=data.get("volume"),
            atp=paise(data.get("atp")),
            oi=data.get("oi"),
            bid=paise(data.get("bid")),
            ask=paise(data.get("ask")),
            bid_qty=data.get("bid_qty"),
            ask_qty=data.get("ask_qty"),
            source=data.get("source") or "",
            seq=data.get("seq"),
            oi_only=bool(data.get("oi_only")),
        )


@dataclass(slots=True)
class Candle:
    key: str
    minute: int
    open: int
    high: int
    low: int
    close: int
    volume: int = 0
    oi: int | None = None
    ticks: int = 0
    source: str = ""
    final: bool = False
    revised: bool = False
    backfilled: bool = False

    @property
    def shown_source(self) -> str:
        return f"{HISTORY_SOURCE}{self.source}" if self.backfilled else self.source

    def to_dict(self) -> dict[str, Any]:
        out = {
            "key": self.key,
            "minute": self.minute,
            "open": rupees(self.open),
            "high": rupees(self.high),
            "low": rupees(self.low),
            "close": rupees(self.close),
            "volume": self.volume,
            "oi": self.oi,
            "ticks": self.ticks,
            "source": self.shown_source,
            "final": self.final,
            "revised": self.revised,
        }
        if self.backfilled:
            out["backfilled"] = True
        return out


GREEK_MODELS = ("lbr", "mcx")
FORWARD_SOURCES = {
    0: "none",
    1: "parity",
    2: "alternate",
    3: "carried",
    4: "fallback",
    5: "future",
    7: "index",
}


def finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


@dataclass(slots=True)
class GreekRow:
    key: str
    minute: int
    iv: float
    delta: float
    gamma: float
    theta: float
    vega: float
    forward: float
    tte: float
    model: int = 0
    source: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "minute": self.minute,
            "iv": finite(self.iv),
            "delta": finite(self.delta),
            "gamma": finite(self.gamma),
            "theta": finite(self.theta),
            "vega": finite(self.vega),
            "forward": finite(self.forward),
            "tte": finite(self.tte),
            "model": GREEK_MODELS[self.model] if self.model < len(GREEK_MODELS) else str(self.model),
            "forward_source": FORWARD_SOURCES.get(self.source, str(self.source)),
        }


@dataclass(slots=True)
class TickBatch:
    connection: str
    account: int
    epoch: int
    ticks: list[Tick] = field(default_factory=list)
