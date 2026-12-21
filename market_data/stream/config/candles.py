from __future__ import annotations

import os

AHEAD_MS = 5_000
CARRY_WAIT_MS = 3_000
CLOSE_FALLBACK_MS = 1_500
FEED_LIVE_MS = 3_000
TIMER_SLACK_MS = 2
CLOSE_GRACE_MS = {"NSE": 0, "BSE": 0, "MCX": 0, "DELTA": 0}
EXCHANGE_FALLBACK_MS = {"NSE": 1_500, "BSE": 1_500, "MCX": 2_800, "DELTA": 800}
CLOCK_CLOSE_MS: dict[str, int | None] = {"NSE": 500, "BSE": 600, "MCX": None, "DELTA": 350}
CLOSE_ENV = "MINUTE_CLOSE_MS"
TRADE_CANDLES = frozenset({"DELTA"})
ROUND_THE_CLOCK = frozenset({"DELTA"})


def parse_close_rules(text: str | None) -> dict[str, int | None]:
    rules: dict[str, int | None] = {}
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        exchange, sep, value = part.partition("=")
        exchange = exchange.strip().upper()
        value = value.strip().lower()
        if not sep or exchange not in CLOCK_CLOSE_MS:
            raise ValueError(f"{CLOSE_ENV}: expected EXCHANGE=ms or EXCHANGE=crossing, got {part!r}")
        if value == "crossing":
            rules[exchange] = None
            continue
        if not value.isdigit() or int(value) > 10_000:
            raise ValueError(f"{CLOSE_ENV}: {exchange} needs 0-10000 ms or 'crossing', got {value!r}")
        rules[exchange] = int(value)
    return rules


def close_rules(text: str | None = None) -> dict[str, int | None]:
    found = dict(CLOCK_CLOSE_MS)
    found.update(parse_close_rules(os.environ.get(CLOSE_ENV) if text is None else text))
    return found
