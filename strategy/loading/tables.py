from __future__ import annotations

import datetime as dt

INDEX_LOT_SIZE = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
    "SENSEX": 20,
    "FINNIFTY": 60,
    "MIDCPNIFTY": 120,
    "NIFTYNXT50": 25,
    "BANKEX": 30,
}
INDEX_STRIKE_DIFF = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
    "SENSEX": 100,
    "FINNIFTY": 50,
    "MIDCPNIFTY": 25,
    "NIFTYNXT50": 100,
    "BANKEX": 100,
}
MCX_ROOTS = ("GOLD", "GOLDM", "SILVER", "SILVERM", "NATURALGAS", "NATGASMINI", "CRUDEOIL", "CRUDEOILM")
MCX_LOT_SIZE = {
    "GOLD": 100,
    "GOLDM": 10,
    "SILVER": 30,
    "SILVERM": 5,
    "NATURALGAS": 1250,
    "NATGASMINI": 250,
    "CRUDEOIL": 100,
    "CRUDEOILM": 10,
}
INDIA_VIX = "INDIAVIX"

INDIAN_MAPS = {
    "index": {"LOT_SIZE": INDEX_LOT_SIZE, "STRIKE_DIFF": INDEX_STRIKE_DIFF},
    "mcx": {
        "LOT_SIZE": MCX_LOT_SIZE,
        "STRIKE_DIFF": dict.fromkeys(MCX_ROOTS),
        "CONTINUOUS_FUTURES": {root: [f"{root}-I", f"{root}-II", f"{root}-III"] for root in MCX_ROOTS},
    },
    "stock": {"INDIA_VIX": INDIA_VIX, "INDEX_REFERENCE_SYMBOLS": (INDIA_VIX,)},
}
INDIAN_LAZY_MAPS = {"stock": {"ALIASES": "strategy.sdk.base.multi:STOCK_ALIASES"}}
DELTA_CONTRACTS = {"EPOCH": dt.datetime(1970, 1, 1)}

__all__ = ["DELTA_CONTRACTS", "INDIAN_LAZY_MAPS", "INDIAN_MAPS"]
