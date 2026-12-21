from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

STRATEGY_PAGE = 50
LEG_PAGE = 20
TRADE_PAGE = 50
ORDER_PAGE = 50
UNDERLYING_PAGE = 100
STRATEGY_CAP = 60
LEG_CAP = 30
TRADE_CAP = 80
ORDER_CAP = 80
UNDERLYING_CAP = 200
SEARCH_CAP = 100
LOG_CAP = 200
UPDATE_CAP = 50
CHAIN_STRIKES = 21
CANDLE_PAGE = 150
CANDLE_CAP = 400
GREEKS_PAGE = 150
GREEKS_CAP = 400

STRATEGIES = (STRATEGY_PAGE, STRATEGY_CAP)
LEGS = (LEG_PAGE, LEG_CAP)
TRADES = (TRADE_PAGE, TRADE_CAP)
ORDERS = (ORDER_PAGE, ORDER_CAP)
UNDERLYINGS = (UNDERLYING_PAGE, UNDERLYING_CAP)

STRATEGY_KEYS = (
    "id",
    "name",
    "kind",
    "state",
    "state_message",
    "desired_state",
    "autorun",
    "entries_paused",
    "next_session",
    "currency",
    "legs",
    "pnl",
    "pnl_usd",
)
STRATEGY_PARAMS = ("symbol", "symbols", "segment", "timeframe")
STRATEGY_ACCOUNT_KEYS = ("account_id", "label", "broker", "multiplier", "leverage", "enabled", "connected")
OVERVIEW_STRATEGY_KEYS = (
    "id",
    "name",
    "mode",
    "kind",
    "state",
    "state_message",
    "desired_state",
    "running",
    "entries_paused",
    "autorun",
    "symbol",
    "currency",
    "open_legs",
    "waiting_legs",
    "attention",
    "money",
)
OVERVIEW_ACCOUNT_KEYS = (
    "account_id",
    "label",
    "multiplier",
    "enabled",
    "open_lots",
    "open_legs",
    "money",
    "errors",
)
LEG_KEYS = (
    "uid",
    "strategy_id",
    "strategy_name",
    "strategy_state",
    "cycle",
    "name",
    "display",
    "instrument",
    "side",
    "lots",
    "qty",
    "open_lots",
    "state",
    "phase",
    "final",
    "attention",
    "no_price_since_ms",
    "mode",
    "currency",
    "entry_price",
    "entry_at",
    "exit_price",
    "exit_at",
    "exit_reason",
    "sl_levels",
    "target_levels",
    "mark",
    "open_pnl",
    "booked_pnl",
    "pnl",
)
LEG_ACCOUNT_KEYS = (
    "account_id",
    "label",
    "multiplier",
    "lots",
    "status",
    "entered",
    "exited",
    "entry_avg",
    "exit_avg",
    "open_pnl",
    "pnl",
    "error",
    "stop_state",
    "broker_mismatch",
)
TRADE_KEYS = (
    "id",
    "leg_uid",
    "strategy_id",
    "strategy_name",
    "leg_name",
    "cycle",
    "account_id",
    "account",
    "mode",
    "display",
    "instrument",
    "side",
    "lots",
    "qty",
    "currency",
    "entry_at",
    "entry_price",
    "exit_at",
    "exit_price",
    "exit_reason",
    "exit_remark",
    "gross_pnl",
    "transaction_cost",
    "brokerage",
    "net_pnl",
    "recon_status",
)
ORDER_KEYS = (
    "intent_id",
    "strategy_id",
    "source",
    "account_id",
    "account_label",
    "instrument",
    "instrument_name",
    "side",
    "quantity",
    "quantity_unit",
    "order_type",
    "price",
    "trigger_price",
    "product",
    "status",
    "final",
    "filled_qty",
    "pending_qty",
    "average_price",
    "broker_status",
    "reason",
    "error",
    "created_at",
)
INSTRUMENT_LEFT_OUT = ("brokers", "contract")
SCHEDULE_STRATEGY_KEYS = ("id", "name", "symbol", "state", "autorun", "rule")
SCHEDULE_MARKET_KEYS = ("segment", "open", "hours")
SCHEDULE_EVENT_KEYS = ("kind", "title", "detail", "importance")

STRATEGIES_NOTE = (
    "Compact rows. get_strategy has one strategy's description, parameters, execution settings and code. "
    "Use offset (next_offset) for the next page and state, kind, symbol or search to narrow the list."
)
OVERVIEW_NOTE = (
    "strategies lists only the strategies that run, hold or wait on legs, need attention or have P&L today; "
    "strategies_left_out counts the others (all_strategies=true lists them too, list_strategies has every one). "
    "Legs are compact: get_leg has one leg's orders and settings."
)
LEGS_NOTE = "Compact rows. get_leg has one leg's orders, stops, re-entry and execution settings."
TRADES_NOTE = "Compact rows. get_trade has one trade's full charges breakdown and reconciliation detail."
ORDERS_NOTE = "Compact rows. get_order has one order's broker children, trades and events."
INSTRUMENTS_NOTE = "Broker symbols and contract details are left out: get_instrument has them for one key."
CHAIN_NOTE = (
    "Each strike lists the call's and the put's instrument key and symbol. Pass brokers to add those brokers' "
    "symbols, and around (a price) to list only the strikes nearest it."
)
SCHEDULE_NOTE = (
    "Each day: runs lists the strategies that run by their rule; entries lists the others (skipped, changed for "
    "that day or with a note). Pass strategy_id for one strategy, jobs=true for the day's jobs."
)

LIMIT = "Rows per page."
DELTA_WORDS = "DELTA_FO is Delta Exchange (BTC, ETH)"
DERIVATIVE_SEGMENT = {
    "type": "string",
    "enum": ["NSE_FO", "BSE_FO", "MCX_FO", "DELTA_FO"],
    "description": f"{DELTA_WORDS}. Found from the underlying when left out.",
}
UNDERLYING_SEGMENT = {
    "type": "string",
    "enum": ["NSE_FO", "BSE_FO", "MCX_FO", "NSE_EQ", "BSE_EQ", "DELTA_FO"],
    "description": f"{DELTA_WORDS} and other crypto perpetuals. Left out: the Indian segments, and Delta "
    "Exchange's matches too when q is given.",
}
SEARCH_SEGMENT = {
    "type": "string",
    "enum": [
        "NSE_EQ",
        "NSE_FO",
        "BSE_EQ",
        "BSE_FO",
        "MCX_FO",
        "NSE_INDEX",
        "BSE_INDEX",
        "MCX_INDEX",
        "DELTA_FO",
    ],
    "description": f"{DELTA_WORDS}. Every segment when left out.",
}
RESOLVE_SEGMENT = {
    "type": "string",
    "enum": [
        "NSE_FO",
        "BSE_FO",
        "MCX_FO",
        "DELTA_FO",
        "NSE_EQ",
        "BSE_EQ",
        "NSE_INDEX",
        "BSE_INDEX",
        "MCX_INDEX",
    ],
    "description": "With underlying: NSE_FO, BSE_FO, MCX_FO or DELTA_FO (BTC, ETH), found from the underlying "
    "when left out. With symbol: NSE_EQ (the default), BSE_EQ or an index segment.",
}
INSTRUMENT_TYPE = {"type": "string", "enum": ["CE", "PE", "FUT"]}
KEY_HELP = {
    "description": "An instrument key, e.g. NSE_FO:47357, NSE_INDEX:26000 or DELTA_FO:27 (search_instruments, "
    "resolve_instrument)."
}
UNDERLYING_HELP = {"description": "e.g. NIFTY, BANKNIFTY, SENSEX, CRUDEOIL, RELIANCE, BTC or ETH."}
CALENDAR_SEGMENT = {
    "type": "string",
    "enum": ["NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO", "BSE_EQ", "DELTA_FO"],
    "description": "DELTA_FO is Delta Exchange (round the clock).",
}
PRICE_INTERVAL = {
    "type": "string",
    "enum": ["1m", "3m", "5m", "15m", "30m", "1h", "1d"],
    "description": "Default 1m.",
}
ORDER_STATUS = {
    "type": "string",
    "enum": ["PENDING", "EXECUTED", "CANCELLED", "REJECTED"],
    "description": "PENDING is still working at the broker.",
}
ORDER_STRATEGY_ID = {
    "anyOf": [{"type": "integer", "minimum": 1}, {"type": "string", "minLength": 1}],
    "description": "Only this strategy's orders (its id).",
}
HISTORY_KIND = {"type": "string", "enum": ["spot", "equity", "future", "option"]}
ROUTE_HINTS: dict[str, dict[str, dict[str, Any]]] = {
    "get_instrument": {"key": KEY_HELP},
    "get_candles": {"key": KEY_HELP},
    "get_live_candles": {"key": KEY_HELP},
    "get_live_greeks": {"key": KEY_HELP},
    "get_underlying_price": {"key": KEY_HELP, "underlying": UNDERLYING_HELP},
    "list_expiries": {"underlying": UNDERLYING_HELP},
    "get_option_chain": {"underlying": UNDERLYING_HELP},
    "list_futures": {"underlying": UNDERLYING_HELP},
    "resolve_instrument": {"underlying": UNDERLYING_HELP},
    "search_instruments": {"q": {"description": "Words to match, e.g. NIFTY 26000 CE, RELIANCE or BTC."}},
    "list_underlyings": {"q": {"description": "Part of the name, e.g. NIFTY or BTC."}},
    "list_orders": {"strategy_id": {"description": "Only this strategy's orders (its id)."}},
    "get_order": {"intent_id": {"description": "The order's intent_id from list_orders or get_leg."}},
}
EXPIRY_TYPE = {"type": "string", "enum": ["OPT", "FUT"], "description": "OPT or FUT; both when left out."}
OFFSET = {
    "type": "integer",
    "minimum": 0,
    "description": "Rows to skip: the next_offset of the previous page.",
}


def limit(default: int, cap: int, accepted: int | None = None) -> dict[str, Any]:
    text = f"{LIMIT} Default {default}, at most {cap}"
    if accepted is None or accepted <= cap:
        return {"type": "integer", "minimum": 1, "maximum": cap, "description": f"{text}."}
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": accepted,
        "description": f"{text}: a larger limit returns {cap} rows and the next page's position.",
    }


def size(arguments: dict[str, Any], default: int, cap: int) -> int:
    return min(arguments.get("limit") or default, cap)


def _pick(row: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(row, dict):
        return row
    return {key: row[key] for key in keys if key in row}


def _paged(
    rows: list[Any],
    arguments: dict[str, Any],
    page: tuple[int, int],
    slot: str,
    note: str,
    whole: bool = True,
) -> dict[str, Any]:
    offset = arguments.get("offset") or 0
    rows_per_page = size(arguments, *page)
    end = offset + rows_per_page
    out: dict[str, Any] = {"total": len(rows)} if whole or len(rows) <= end else {}
    return {
        **out,
        "offset": offset,
        "limit": rows_per_page,
        "next_offset": end if end < len(rows) else None,
        slot: rows[offset:end],
        "note": note,
    }


def _server_paged(
    rows: list[Any],
    arguments: dict[str, Any],
    page: tuple[int, int],
    slot: str,
    note: str,
) -> dict[str, Any]:
    offset = arguments.get("offset") or 0
    rows_per_page = size(arguments, *page)
    more = len(rows) > rows_per_page
    shown = rows[:rows_per_page]
    out: dict[str, Any] = {} if more else {"total": offset + len(shown)}
    return {
        **out,
        "offset": offset,
        "limit": rows_per_page,
        "next_offset": offset + rows_per_page if more else None,
        slot: shown,
        "note": note,
    }


def fetch_more(arguments: dict[str, Any], page: tuple[int, int], maximum: int) -> int:
    return min(maximum, (arguments.get("offset") or 0) + size(arguments, *page) + 1)


def strategy_row(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    out = _pick(row, STRATEGY_KEYS)
    params = row.get("params") if isinstance(row.get("params"), dict) else {}
    out.update({key: params[key] for key in STRATEGY_PARAMS if params.get(key) not in (None, "", [])})
    out["accounts"] = [_pick(item, STRATEGY_ACCOUNT_KEYS) for item in row.get("accounts") or []]
    check = row.get("check")
    if isinstance(check, dict):
        out["code_ok"] = check.get("ok")
    return out


def _matches(row: dict[str, Any], arguments: dict[str, Any]) -> bool:
    if arguments.get("state") and row.get("state") != arguments["state"]:
        return False
    if arguments.get("kind") and row.get("kind") != arguments["kind"]:
        return False
    params = row.get("params") if isinstance(row.get("params"), dict) else {}
    symbol = str(arguments.get("symbol") or "").strip().upper()
    if symbol:
        symbols = {
            str(params.get("symbol") or "").upper(),
            *(str(s).upper() for s in params.get("symbols") or []),
        }
        if symbol not in symbols:
            return False
    search = str(arguments.get("search") or "").strip().lower()
    if search and search not in str(row.get("name") or "").lower() and search != str(row.get("id")):
        return False
    return True


def strategies(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, list):
        return payload
    rows = [strategy_row(row) for row in payload if isinstance(row, dict) and _matches(row, arguments)]
    return _paged(rows, arguments, STRATEGIES, "strategies", STRATEGIES_NOTE)


def leg_row(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    out = _pick(row, LEG_KEYS)
    out["accounts"] = [_pick(item, LEG_ACCOUNT_KEYS) for item in row.get("accounts") or []]
    return out


def legs(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("legs"), list):
        return payload
    rows = [leg_row(row) for row in payload["legs"]]
    return {"summary": payload.get("summary"), **_server_paged(rows, arguments, LEGS, "legs", LEGS_NOTE)}


def _active(row: dict[str, Any]) -> bool:
    if row.get("state") != "stopped" or row.get("desired_state") != "stopped" or row.get("running"):
        return True
    if row.get("open_legs") or row.get("waiting_legs") or row.get("attention") or row.get("money"):
        return True
    return any(isinstance(item, dict) and item.get("errors") for item in row.get("accounts") or [])


def _overview_strategy(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    out = _pick(row, OVERVIEW_STRATEGY_KEYS)
    out["accounts"] = [_pick(item, OVERVIEW_ACCOUNT_KEYS) for item in row.get("accounts") or []]
    return out


def overview(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    rows = [row for row in payload.get("strategies") or [] if isinstance(row, dict)]
    shown = rows if arguments.get("all_strategies") else [row for row in rows if _active(row)]
    out["strategies"] = [_overview_strategy(row) for row in shown]
    out["strategies_left_out"] = len(rows) - len(shown)
    if isinstance(payload.get("legs"), list):
        out["legs"] = [leg_row(row) for row in payload["legs"]]
    out["note"] = OVERVIEW_NOTE
    return out


def trades(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, list):
        return payload
    rows = [_pick(row, TRADE_KEYS) for row in payload]
    return _server_paged(rows, arguments, TRADES, "trades", TRADES_NOTE)


def orders(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, list):
        return payload
    rows = [_pick(row, ORDER_KEYS) for row in payload]
    return _server_paged(rows, arguments, ORDERS, "orders", ORDERS_NOTE)


def _instrument(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    return {key: value for key, value in row.items() if key not in INSTRUMENT_LEFT_OUT}


def instruments(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return payload
    return {**payload, "results": [_instrument(row) for row in payload["results"]], "note": INSTRUMENTS_NOTE}


def underlyings(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return payload
    offset = arguments.get("offset") or 0
    rows_per_page = size(arguments, *UNDERLYINGS)
    rows = payload["results"]
    more = len(rows) > offset + rows_per_page or bool(payload.get("truncated"))
    return {
        **payload,
        "offset": offset,
        "limit": rows_per_page,
        "next_offset": offset + rows_per_page if more else None,
        "results": rows[offset : offset + rows_per_page],
    }


def _side(side: Any, keep_brokers: bool) -> Any:
    if not isinstance(side, dict):
        return side
    out = {"key": side.get("key"), "symbol": side.get("symbol")}
    if keep_brokers and side.get("brokers"):
        out["brokers"] = side["brokers"]
    return out


def chain(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        return payload
    rows = [row for row in payload["rows"] if isinstance(row, dict)]
    around = arguments.get("around")
    if around is not None:
        count = arguments.get("strikes") or CHAIN_STRIKES
        nearest = sorted(rows, key=lambda row: abs(float(row.get("strike") or 0) - float(around)))[:count]
        rows = sorted(nearest, key=lambda row: float(row.get("strike") or 0))
    keep = bool(arguments.get("brokers"))
    out = {key: value for key, value in payload.items() if key not in ("rows", "strikes")}
    out["strike_count"] = len(payload["rows"])
    out["rows"] = [
        {"strike": row.get("strike"), "ce": _side(row.get("ce"), keep), "pe": _side(row.get("pe"), keep)}
        for row in rows
    ]
    out["note"] = CHAIN_NOTE
    return out


def _schedule_day(day: Any, wanted: int | None, jobs: bool) -> Any:
    if not isinstance(day, dict):
        return day
    out = {key: day[key] for key in ("date", "weekday", "today") if key in day}
    out["markets"] = [_pick(item, SCHEDULE_MARKET_KEYS) for item in day.get("markets") or []]
    out["events"] = [
        {key: value for key, value in _pick(item, SCHEDULE_EVENT_KEYS).items() if value is not None}
        for item in day.get("events") or []
        if not (isinstance(item, dict) and item.get("minor"))
    ]
    runs: list[Any] = []
    entries: list[Any] = []
    for entry in day.get("entries") or []:
        if not isinstance(entry, dict) or (wanted is not None and entry.get("strategy_id") != wanted):
            continue
        if entry.get("state") == "runs" and not entry.get("override") and not entry.get("note"):
            runs.append(entry.get("strategy_id"))
        else:
            entries.append({key: value for key, value in entry.items() if value not in (None, "")})
    out["runs"] = runs
    out["entries"] = entries
    if jobs:
        out["jobs"] = day.get("jobs") or []
    return out


def schedule(arguments: dict[str, Any], payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    wanted = arguments.get("strategy_id")
    out = {key: value for key, value in payload.items() if key not in ("strategies", "days")}
    out["strategies"] = [
        _pick(row, SCHEDULE_STRATEGY_KEYS)
        for row in payload.get("strategies") or []
        if wanted is None or (isinstance(row, dict) and row.get("id") == wanted)
    ]
    out["days"] = [
        _schedule_day(day, wanted, bool(arguments.get("jobs"))) for day in payload.get("days") or []
    ]
    out["note"] = SCHEDULE_NOTE
    return out


@dataclass(frozen=True)
class View:
    properties: dict[str, Any] = field(default_factory=dict)
    local: tuple[str, ...] = ()
    query: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None
    shape: Callable[[dict[str, Any], Any], Any] | None = None


def _orders_query(a: dict[str, Any], q: dict[str, Any]) -> dict[str, Any]:
    out = {**q, "limit": min(1000, size(a, *ORDERS) + 1)}
    if a.get("offset"):
        out["offset"] = a["offset"]
    else:
        out.pop("offset", None)
    if a.get("strategy_id") is not None:
        out["strategy_id"] = str(a["strategy_id"])
    return out


ROUTE_VIEWS = {
    "list_orders": View(
        {
            "limit": limit(ORDER_PAGE, ORDER_CAP, 1000),
            "offset": OFFSET,
            "status": ORDER_STATUS,
            "strategy_id": ORDER_STRATEGY_ID,
        },
        (),
        _orders_query,
        orders,
    ),
    "get_candles": View(
        {"limit": limit(CANDLE_PAGE, CANDLE_CAP)},
        query=lambda a, q: {**q, "limit": size(a, CANDLE_PAGE, CANDLE_CAP)},
    ),
    "get_continuous_candles": View(
        {"limit": limit(CANDLE_PAGE, CANDLE_CAP)},
        query=lambda a, q: {**q, "limit": size(a, CANDLE_PAGE, CANDLE_CAP)},
    ),
    "get_straddle_candles": View(
        {"limit": limit(CANDLE_PAGE, CANDLE_CAP)},
        query=lambda a, q: {**q, "limit": size(a, CANDLE_PAGE, CANDLE_CAP)},
    ),
    "get_daily_candles": View(
        {"limit": limit(CANDLE_PAGE, CANDLE_CAP)},
        query=lambda a, q: {**q, "limit": size(a, CANDLE_PAGE, CANDLE_CAP)},
    ),
    "get_live_greeks": View(
        {"limit": limit(GREEKS_PAGE, GREEKS_CAP)},
        query=lambda a, q: {**q, "limit": size(a, GREEKS_PAGE, GREEKS_CAP)},
    ),
    "search_instruments": View(
        {
            "limit": limit(50, SEARCH_CAP, 200),
            "segment": SEARCH_SEGMENT,
        },
        query=lambda a, q: {**q, "limit": size(a, 50, SEARCH_CAP)},
        shape=instruments,
    ),
    "list_expiries": View({"segment": DERIVATIVE_SEGMENT, "type": EXPIRY_TYPE}),
    "get_segment_day": View({"segment": CALENDAR_SEGMENT}),
    "get_underlying_price": View({"interval": PRICE_INTERVAL}),
    "list_history_instruments": View({"kind": HISTORY_KIND}),
    "list_futures": View({"segment": DERIVATIVE_SEGMENT}),
    "resolve_instrument": View({"segment": RESOLVE_SEGMENT, "type": INSTRUMENT_TYPE}),
    "list_underlyings": View(
        {
            "limit": limit(UNDERLYING_PAGE, UNDERLYING_CAP, 25000),
            "offset": OFFSET,
            "segment": UNDERLYING_SEGMENT,
        },
        ("offset",),
        lambda a, q: {**q, "limit": fetch_more(a, UNDERLYINGS, 25000)},
        underlyings,
    ),
    "get_option_chain": View(
        {
            "segment": DERIVATIVE_SEGMENT,
            "around": {
                "type": "number",
                "description": "A price, such as the underlying's (get_underlying_price): list only the strikes "
                "nearest it. Use it with brokers, whose symbols make each row long.",
            },
            "strikes": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": f"How many strikes nearest around to list. Default {CHAIN_STRIKES}.",
            },
        },
        ("around", "strikes"),
        shape=chain,
    ),
}
