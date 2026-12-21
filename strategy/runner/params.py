from __future__ import annotations

from typing import Any

TRADING_DAYS_ALIASES = {"exp": "dte", "day": "days"}

DEFAULT_PARAMS: dict[str, Any] = {
    "symbol": None,
    "symbols": [],
    "segment": None,
    "timeframe": 1,
    "intraday": True,
    "sl_on_high_low": True,
    "wt_on_pos": True,
    "trading_days_by": "all",
    "trading_days": [],
    "wait_for_greeks": False,
    "fresh": False,
    "extra": {},
}


def resolve_params(given: dict[str, Any] | None, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    params = dict(DEFAULT_PARAMS)
    params.update(defaults or {})
    params.update({k: v for k, v in (given or {}).items() if v is not None or k == "segment"})
    params["timeframe"] = max(1, int(params.get("timeframe") or 1))
    by = str(params.get("trading_days_by") or "all").lower()
    params["trading_days_by"] = TRADING_DAYS_ALIASES.get(by, by)
    params["trading_days"] = list(params.get("trading_days") or [])
    params["extra"] = dict(params.get("extra") or {})
    symbols = params.get("symbols") or []
    if isinstance(symbols, str):
        symbols = symbols.split(",")
    params["symbols"] = list(
        dict.fromkeys(str(item).strip().upper() for item in symbols if str(item).strip())
    )
    return params
