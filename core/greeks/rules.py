from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from datetime import date

from ..marketdata.ticks import FORWARD_SOURCES, GREEK_MODELS

PATH_A = "A"
PATH_B = "B"
PATH_C = "C"
PATH_D = "D"

OPEN_ATM_UNDERLYINGS = frozenset({("NSE_FO", "NIFTY"), ("NSE_FO", "BANKNIFTY"), ("BSE_FO", "SENSEX")})
DELTA_SEGMENT = "DELTA_FO"
DELTA_INDEXES = {"BTC": "DELTA_INDEX:1", "ETH": "DELTA_INDEX:2"}
OPTION_SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO", DELTA_SEGMENT)
INDEX_SEGMENT = {"NSE_FO": "NSE_INDEX", "BSE_FO": "BSE_INDEX", DELTA_SEGMENT: "DELTA_INDEX"}

MODEL_LBR = GREEK_MODELS.index("lbr")
MODEL_MCX = GREEK_MODELS.index("mcx")
MODEL_NAMES = dict(enumerate(GREEK_MODELS))

SOURCE_NAMES = dict(FORWARD_SOURCES)
SOURCE_CODES = {name: code for code, name in SOURCE_NAMES.items()}
SOURCE_NONE = SOURCE_CODES["none"]
SOURCE_PARITY = SOURCE_CODES["parity"]
SOURCE_ALTERNATE = SOURCE_CODES["alternate"]
SOURCE_CARRIED = SOURCE_CODES["carried"]
SOURCE_FALLBACK = SOURCE_CODES["fallback"]
SOURCE_FUTURE = SOURCE_CODES["future"]
SOURCE_INDEX = SOURCE_CODES["index"]


def path_for(segment: str, name: str) -> str:
    if segment == "MCX_FO":
        return PATH_C
    if segment == DELTA_SEGMENT:
        return PATH_D
    if (segment, name) in OPEN_ATM_UNDERLYINGS:
        return PATH_A
    return PATH_B


def model_for(path: str) -> int:
    return MODEL_MCX if path in (PATH_C, PATH_D) else MODEL_LBR


def reference_order(futures: Sequence[date], expiry: date, path: str | None = None) -> list[int]:
    if path == PATH_C:
        return sorted(range(len(futures)), key=lambda i: (futures[i], i))
    later = sorted((i for i, day in enumerate(futures) if day >= expiry), key=lambda i: (futures[i], i))
    earlier = sorted((i for i, day in enumerate(futures) if day < expiry), key=lambda i: (futures[i], i))
    return later + earlier[::-1]


def reference_future(futures: Sequence[date], expiry: date, path: str | None = None) -> int | None:
    order = reference_order(futures, expiry, path)
    return order[0] if order else None


def nearest_strike(strikes: Sequence[float], price: float) -> float:
    at = bisect_left(strikes, price)
    if at <= 0:
        return strikes[0]
    if at >= len(strikes):
        return strikes[-1]
    below, above = strikes[at - 1], strikes[at]
    return below if abs(below - price) <= abs(above - price) else above


def parity(path: str, strike: float, call: float, put: float) -> float:
    if path == PATH_A:
        return strike + (call - put)
    return strike + call - put
