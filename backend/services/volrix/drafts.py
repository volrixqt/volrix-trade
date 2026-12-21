from __future__ import annotations

import json
import re
import secrets
from typing import Any
from urllib.parse import unquote, urlsplit

from core.strategies.strategy_code import MAX_CODE_BYTES

from ...schemas.volrix import MAX_FILE_BYTES
from ..strategies.code_check import check
from ..strategies.spec import (
    DELTA_SEGMENT,
    MAX_DESCRIPTION,
    MAX_NAME,
    TIMEFRAMES,
    ParamsIn,
    clean_params,
    new_params,
)

FILE_TYPE = "volrix.strategies"
FILE_VERSION = 1
MAX_FILE_STRATEGIES = 100
MAX_TITLE = 160
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
SHARE_SEGMENTS = ("shared-strategy", "shared")
HIDDEN = "The author hid this strategy's code, so it can't be imported."

MARKET_SEGMENTS: dict[str, str | None] = {
    "india_index_fno": None,
    "india_stock_fno": "NSE_FO",
    "india_mcx": "MCX_FO",
    "delta_exchange": DELTA_SEGMENT,
}
MARKET_NAMES = {
    "india_index_fno": "Index F&O",
    "india_stock_fno": "Stock F&O",
    "india_mcx": "MCX",
    "delta_exchange": "Delta Exchange",
    "binance_perp": "Binance perpetuals",
}
UNSUPPORTED = {
    "binance_perp": "Volrix Trade doesn't trade Binance perpetuals, so this strategy can't run here.",
}


class DraftError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def shared_token(text: str) -> str:
    value = unquote((text or "").strip())
    if TOKEN.fullmatch(value):
        return value
    parts = urlsplit(value if "://" in value else f"https://{value}")
    segments = [segment for segment in parts.path.split("/") if segment]
    for index, segment in enumerate(segments[:-1]):
        if segment in SHARE_SEGMENTS and TOKEN.fullmatch(segments[index + 1]):
            return segments[index + 1]
    raise DraftError("Paste a shared strategy link, like https://app.volrix.ai/shared-strategy/….")


def read_file(text: str) -> tuple[list[dict[str, Any]], str | None]:
    if len(text.encode()) > MAX_FILE_BYTES:
        raise DraftError("This file is larger than 4 MB, more than a Volrix export holds.")
    try:
        document = json.loads(text)
    except ValueError:
        raise DraftError("This isn't a Volrix export: the file isn't JSON.") from None
    if not isinstance(document, dict) or document.get("type") != FILE_TYPE:
        raise DraftError("This isn't a Volrix strategies file. Download one from Strategies on volrix.ai.")
    if document.get("version") != FILE_VERSION:
        raise DraftError(
            f"This file is version {document.get('version')}; Volrix Trade reads version {FILE_VERSION}. "
            "Download it again from volrix.ai."
        )
    items = document.get("strategies")
    if not isinstance(items, list) or not items:
        raise DraftError("This file has no strategies in it.")
    if len(items) > MAX_FILE_STRATEGIES:
        raise DraftError(f"This file has {len(items)} strategies; a Volrix export holds at most 100.")
    folder = document.get("folder")
    return [item if isinstance(item, dict) else {} for item in items], (
        str(folder)[:80] if isinstance(folder, str) and folder.strip() else None
    )


def free_name(title: str, taken: set[str]) -> str:
    base = " ".join(title.split())[:MAX_NAME] or "Volrix strategy"
    if base not in taken:
        return base
    for number in range(2, 1000):
        suffix = f" ({number})"
        name = base[: MAX_NAME - len(suffix)] + suffix
        if name not in taken:
            return name
    return base[: MAX_NAME - 9] + f" {secrets.token_hex(4)}"


def timeframe_of(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = re.fullmatch(r"\s*(\d+)\s*(m|min|mins|minute|minutes)?\s*", str(value or ""))
    return int(match.group(1)) if match else None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _config(item: dict[str, Any]) -> dict[str, Any]:
    config = item.get("config")
    return config if isinstance(config, dict) else {}


def market_of(item: dict[str, Any]) -> str | None:
    return _text(item.get("market")) or _text(_config(item).get("market")) or None


def symbol_of(item: dict[str, Any]) -> str:
    return (_text(item.get("symbol")) or _text(_config(item).get("symbol"))).upper()


def given_params(item: dict[str, Any], detected: dict[str, Any], notes: list[str]) -> dict[str, Any]:
    config = _config(item)
    given: dict[str, Any] = {}
    symbol = symbol_of(item)
    if symbol:
        given["symbol"] = symbol
    market = market_of(item)
    segment = MARKET_SEGMENTS.get(market or "")
    if segment is not None:
        given["segment"] = segment
    timeframe = timeframe_of(config.get("timeframe"))
    if timeframe in TIMEFRAMES:
        given["timeframe"] = timeframe
    elif timeframe is not None:
        notes.append(
            f"Volrix ran it on {timeframe}-minute candles, which aren't offered here: choose a timeframe."
        )
    if isinstance(config.get("intraday"), bool):
        given["intraday"] = config["intraday"]
    return {key: value for key, value in given.items() if key not in detected}


def draft(item: dict[str, Any], source: dict[str, Any], taken: set[str]) -> dict[str, Any]:
    title = " ".join(_text(item.get("title")).split())[:MAX_TITLE] or "Untitled strategy"
    code = item.get("code") if isinstance(item.get("code"), str) else ""
    market = market_of(item)
    notes: list[str] = []
    problem = None
    if item.get("code_hidden"):
        problem = HIDDEN
    elif not code.strip():
        problem = "This strategy has no code."
    elif len(code.encode()) > MAX_CODE_BYTES:
        problem = "Its code is larger than 400 kB, the most a strategy here can have."
    elif market in UNSUPPORTED:
        problem = UNSUPPORTED[market]
    params = None
    if problem is None:
        result = check(code, None)
        detected = result.detected if result.classes else {}
        given = given_params(item, detected, notes)
        errors: dict[str, str] = {}
        params = clean_params(new_params(ParamsIn(**given), detected), errors, bool(detected.get("multi")))
        notes.extend(dict.fromkeys(errors.values()))
        if not result.ok:
            notes.extend(result.errors[:3])
    config = _config(item)
    return {
        "title": title,
        "name": free_name(title, taken),
        "description": _text(item.get("description"))[:MAX_DESCRIPTION],
        "code": code if problem is None else None,
        "market": market,
        "market_name": MARKET_NAMES.get(market or "", market.replace("_", " ") if market else None),
        "symbol": symbol_of(item) or None,
        "timeframe": timeframe_of(config.get("timeframe")),
        "intraday": config.get("intraday") if isinstance(config.get("intraday"), bool) else None,
        "params": params,
        "notes": notes,
        "problem": problem,
        "source": source,
    }
