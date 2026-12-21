from __future__ import annotations

import os

DEFAULT_MAX_RSS_MB = 1500.0

STRATEGY_ENV = {
    "POLARS_MAX_THREADS": "2",
    "MALLOC_ARENA_MAX": "2",
    "_RJEM_MALLOC_CONF": "dirty_decay_ms:0,muzzy_decay_ms:0",
}


SANDBOX_ENV = {
    "POLARS_SKIP_CPU_CHECK": "1",
}


def set_strategy_env() -> None:
    for name, value in STRATEGY_ENV.items():
        os.environ.setdefault(name, value)


def max_rss_mb() -> float:
    try:
        return float(os.environ.get("STRATEGY_MAX_RSS_MB", DEFAULT_MAX_RSS_MB))
    except ValueError:
        return DEFAULT_MAX_RSS_MB
