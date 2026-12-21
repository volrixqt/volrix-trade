from __future__ import annotations

import hashlib

KEY = b"volrix-live-compat"


def digest(name: str) -> str:
    return hashlib.blake2s(name.encode(), digest_size=8, key=KEY).hexdigest()


ROOTS = frozenset(
    {
        "4a1e2942bc3738e6",
        "843abff54b41a22d",
        "7cf04d8e72ee7a93",
        "9829e040ceb18e47",
        "ccfda90bb0234f4e",
        "fa81c48822bc0332",
    }
)
DELTA_ROOTS = frozenset({"ccfda90bb0234f4e", "fa81c48822bc0332"})
OTHERS = frozenset({"784e40225b1e09aa"})
CHILDREN = frozenset(
    {
        "9519d75dff6123ab",
        "93cd8e16edacd999",
        "e7ff8b963039251b",
        "6dd253a61b27c30b",
        "429bf7b50a6b60f1",
        "5112dea348a5ba86",
        "28cd478f42687827",
        "d4571c92def91448",
    }
)
MULTI_CHILD = "d4571c92def91448"
DELTA_CHILDREN = {
    "ec5b25c7542896a4": (
        "option_symbol",
        "parse_symbol",
        "resolve_quantity",
        "display_symbol",
        "expiry_key",
        "ist_naive",
        "IST",
        "EXP_FORMAT",
    ),
    "b9992c5617add0d2": (
        "EXPIRY_TYPES",
        "DAILY_SETTLEMENT",
        "daily_cycle_expiry",
        "matches",
        "select_expiries",
        "expiry_exit_candle",
    ),
    "2295bed3625faacc": ("ALIASES", "LOT_SIZE", "asset_name"),
}
INDIAN_ROOTS = {
    "843abff54b41a22d": "index",
    "7cf04d8e72ee7a93": "mcx",
    "9829e040ceb18e47": "stock",
    "4a1e2942bc3738e6": "legacy",
}
MULTI_ROOTS = frozenset({"843abff54b41a22d", "7cf04d8e72ee7a93", "9829e040ceb18e47"})
ENGINE_MARKER = "300941bee7afb735"
INDICATORS_CHILD = "eca09338bdf361e2"
INDICATORS_CLASS = "eb1c95bf36bc932c"
MAPS_CHILD = "2295bed3625faacc"
CALENDAR_CHILD = "b9992c5617add0d2"
CONTRACTS_CHILD = "ec5b25c7542896a4"
INDIAN_CHILDREN = {
    "843abff54b41a22d": frozenset({INDICATORS_CHILD, MAPS_CHILD}),
    "7cf04d8e72ee7a93": frozenset({INDICATORS_CHILD, MAPS_CHILD, CALENDAR_CHILD}),
    "9829e040ceb18e47": frozenset({INDICATORS_CHILD, MAPS_CHILD}),
    "4a1e2942bc3738e6": frozenset({INDICATORS_CHILD}),
}
DELTA_MODULES = frozenset({INDICATORS_CHILD, "cd23515dcd80c987", "6dba5842e42d3567", "540293f5bdab7491"})
RUNNER = "336b9916b2c1cac3"
DATA_HOLDER = "39b945f0b9f3a81e"
RUN_METHODS = frozenset({"0154b38ffb3b9a6d", "610b882aa1d1e727", "140aad4ea899665e"})
RUN_KEYWORDS = {
    "1ae223ebcdf8184c": "symbol",
    "a4506a492481db9e": "symbols",
    "622533d20b2f7ab1": "timeframe",
    "581265fe8f02eb83": "intraday",
    "a56cd6a105dcd251": "sl_on_high_low",
    "87951215c16fe0ef": "wt_on_pos",
    "f798d5828d295f0b": "trading_days",
    "8f2a2659ab99203a": "trading_days_by",
}


def is_root(name: str) -> bool:
    key = digest(name)
    return key in ROOTS or key in OTHERS


def is_runner(name: str | None) -> bool:
    return bool(name) and digest(name) == RUNNER


def run_keyword(name: str | None) -> str | None:
    return RUN_KEYWORDS.get(digest(name)) if name else None


def is_multi_engine(root: str, child: str) -> bool:
    return digest(root) in MULTI_ROOTS and digest(child) == MULTI_CHILD


def is_engine_marker(name: str) -> bool:
    return digest(name) == ENGINE_MARKER
