from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Annotated, Any
from urllib.parse import quote, unquote, urlencode

from fastapi import APIRouter, Depends, Request, Response
from fastapi import routing as fastapi_routing
from fastapi.responses import JSONResponse
from starlette.routing import Match

from core.security.text import STRATEGY_NOTE, clean

from ..schemas.envelope import ENVELOPE_KEYS, is_envelope, unwrap
from ..services.access import auth as auth_module
from ..services.access.auth import INTERNAL_OWNER, READ, READ_TOOL_CALL, token_scope
from ..services.access.client import is_json
from ..services.guide import TOPICS as GUIDE_TOPICS
from ..services.guide import briefing
from . import discovery
from .routes import ROUTES, Route, Shape, request_of, shape_of
from .schema import drop_bad_patterns, problems
from .views import (
    LEG_CAP,
    LEG_PAGE,
    LEGS,
    LOG_CAP,
    OFFSET,
    ROUTE_HINTS,
    ROUTE_VIEWS,
    STRATEGY_CAP,
    STRATEGY_PAGE,
    TRADE_CAP,
    TRADE_PAGE,
    TRADES,
    UPDATE_CAP,
    limit,
    overview,
    schedule,
    size,
    strategies,
    trades,
)
from .views import legs as leg_view

AUTH_DEP = auth_module.current_user_detached
McpUser = Annotated[Any, Depends(AUTH_DEP)]
INTERNAL_AUTH = auth_module.INTERNAL_AUTH
PREFLIGHT_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, MCP-Protocol-Version",
    "Access-Control-Expose-Headers": "WWW-Authenticate",
    "Access-Control-Max-Age": "86400",
}
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Expose-Headers": "WWW-Authenticate",
    "Vary": "Origin, Authorization",
}
BATCH_CONCURRENCY = 8
_ROUTES_LOCK = threading.Lock()

router = APIRouter(prefix="/api/mcp")

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "volrix-trade", "title": "Volrix Trade", "version": "1.0.0"}
INSTRUCTIONS = (
    "Volrix Trade runs the owner's algo strategies on their broker accounts, live or on paper. "
    "Start with get_overview: it lists every account's and strategy's P&L and the problems that need action. "
    "get_guide explains this instance: writing strategy code for its SDK, creating and running strategies, "
    "accounts and segments (BTC and ETH on Delta Exchange), instruments, monitoring and which calls place "
    "real orders; read it before writing or changing a strategy. "
    "Strategies are built and backtested on volrix.ai: to build a new strategy or run a backtest, use volrix.ai's "
    "MCP server (https://mcp.volrix.ai/mcp), and if it isn't connected, ask the user to connect it; then bring the strategy here "
    "with import_volrix_strategy. "
    "Long lists come in pages: pass back next_offset (or next_before) for the next one. "
    "Changes to a running strategy's accounts and multipliers apply from its next entry; open legs keep their size. "
    "A position_mismatch problem means the broker's net differs from the legs': check get_reconcile, and if the "
    "position was closed at the broker, mark_leg_flat is the fix. Closed legs become trades in the trade book "
    "(list_trades, get_performance_report). "
    "The kill switch is kill_switch: for every account or chosen ones it stops the strategies trading there "
    "(a strategy that also trades on other accounts only stops taking new entries on the chosen ones) and, with "
    "action stop_squareoff, exits their open legs. Call it without confirm to see the plan, show it to the user, "
    "then call it again with confirm=true. square_off_everything is the older all-accounts version. "
    "An account can have a daily max loss and max target (BETA; get_/set_account_limits): when one is hit, Volrix "
    "closes its strategy positions, sending each exit once, and blocks new entries there for the day. "
    "Every page of the website has tools here, settings included (get_/set_..._settings, market hours, job times, "
    "static IPs, leverage, Telegram, market data). "
    "Tools marked destructive place, change or cancel real orders, stop trading or delete something: confirm with "
    "the user first."
)
MAX_TEXT = 60_000
MAX_FIELD_TEXT = 200
MAX_FIELD_JSON = 400
LONG_NOTE = (
    "This reply was too long for one message, so long fields were left out. Ask for one item for its full "
    "detail (for a strategy: get_strategy)."
)
READ_ONLY_TOKEN = "This API token can only read, so it can't use this tool."
JSON_ONLY = "Send JSON with Content-Type: application/json."
CALL_TIMEOUT = 60
OUTSIDE = frozenset(
    {
        "start_strategy",
        "stop_strategy",
        "restart_strategy",
        "run_strategies",
        "square_off_strategy",
        "square_off_strategy_account",
        "square_off_account",
        "square_off_everything",
        "kill_switch",
        "exit_leg",
        "exit_leg_account",
        "partial_exit_leg",
        "modify_leg",
        "set_leg_risk",
        "mark_leg_flat",
        "retry_leg_entry",
        "place_leg_stop_order",
        "reenter_leg",
        "place_order",
        "cancel_order",
        "modify_order",
        "preview_test_order",
        "place_test_order",
        "refresh_test_order",
        "cancel_test_order",
        "get_funds",
        "get_account_funds",
        "get_all_broker_positions",
        "get_broker_positions",
        "get_all_order_books",
        "get_order_book",
        "get_reconcile",
        "bulk_accounts",
        "start_broker_login",
        "finish_broker_login",
        "auto_login",
        "check_broker_session",
        "logout_broker",
        "get_account_leverage",
        "set_account_leverage",
        "set_account_limits",
        "resume_account_after_limit",
        "refresh_instruments",
        "refresh_stock_lists",
        "control_stream",
        "control_history",
        "preview_stream",
        "get_public_ip",
        "check_static_ip",
        "find_telegram_chats",
        "send_telegram_test",
        "link_domain",
        "check_domain",
        "sync_market_calendar",
        "list_volrix_strategies",
        "get_volrix_strategy_draft",
        "import_volrix_strategy",
        "draft_strategy_from_link",
        "disconnect_volrix_account",
    }
)
PLACEHOLDER = re.compile(r"\{[^}]+\}")
STREAMING = ("StreamingResponse", "EventSourceResponse")


def _id(name: str) -> dict[str, Any]:
    return {"type": "integer", "minimum": 1, "description": f"The {name} id."}


STRATEGY = {"strategy_id": _id("strategy")}
ACCOUNT = {
    "account_id": {
        "type": "integer",
        "minimum": 1,
        "description": "The broker account id. The Paper account (broker paper) simulates fills; the others trade real money.",
    }
}
MULTIPLIER = {"type": "integer", "minimum": 1, "maximum": 100, "description": "Lots per strategy lot."}
LEVERAGE = {
    "anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "string"}, {"type": "null"}],
    "description": "Delta Exchange accounts only, e.g. 10; null clears it on update.",
}
STRATEGY_REF = {
    "anyOf": [{"type": "integer", "minimum": 1}, {"type": "string", "minLength": 1}],
    "description": "Only this strategy's legs (its id).",
}
LEG = {
    "uid": {
        "type": "string",
        "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$",
        "description": "The leg uid.",
    }
}
DATE = {"type": "string", "format": "date"}
MODE = {
    "type": "string",
    "enum": ["live", "paper"],
    "description": "live: every account but the Paper account; paper: the Paper account.",
}
CURRENCY = {
    "type": "string",
    "enum": ["INR", "USD"],
    "description": "With Settings → Funds on INR (the default), INR includes Delta converted at usd_inr and USD is Delta alone.",
}
COUNT_FROM = {
    "type": "string",
    "enum": ["today", "entry"],
    "description": "How positions held since an earlier day count: entry (default, like the dashboard; everything since "
    "entry, earlier days too) or today (each day from the previous close: what that day alone made). Say which one "
    "you give.",
}
DAY_ACTION = {"type": "string", "enum": ["run", "skip", "clear"]}
NOTE = {"type": "string", "maxLength": 200}
CHARGES = ["stt", "stamp", "exchange", "sebi", "gst", "tradingFee", "brokerageFee", "brokerageGst"]
REPORT_SERIES = ("daywisePnl", "tradewisePnl")


@dataclass(frozen=True)
class Caller:
    app: Any
    headers: dict[str, str] = field(default_factory=dict)
    owner: bool = False
    read_only: bool = False
    user: Any = None
    scope: str | None = None

    @classmethod
    def of(cls, request: Request, user: Any = None) -> Caller:
        headers = {k: v for k, v in request.headers.items() if k.lower() in ("authorization", "cookie")}
        scope = token_scope(request)
        return cls(request.app, headers, read_only=scope == READ, user=user, scope=scope)


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    method: str
    path: Callable[[dict[str, Any]], str]
    properties: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    body: Callable[[dict[str, Any]], Any] | None = None
    query: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    destructive: bool = False
    read_only: bool = False
    shape: Callable[[dict[str, Any], Any], Any] | None = None

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "openWorldHint": self.name in OUTSIDE,
            },
        }


def _clean(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def _joined(values: Any) -> str | None:
    if not values:
        return None
    return ",".join(str(value) for value in values)


def _patch_account(a: dict[str, Any]) -> dict[str, Any]:
    out = _clean({"multiplier": a.get("multiplier"), "enabled": a.get("enabled")})
    if "leverage" in a:
        out["leverage"] = a["leverage"]
    return out


def _add_account(a: dict[str, Any]) -> dict[str, Any]:
    return _clean(
        {
            "account_id": a["account_id"],
            "multiplier": a.get("multiplier") if a.get("multiplier") is not None else 1,
            "leverage": a.get("leverage"),
            "enabled": a.get("enabled"),
        }
    )


def _account_path(base: str, a: dict[str, Any]) -> str:
    return f"/api/legs/{a['uid']}/accounts/{a['account_id']}/{base}"


def _report(a: dict[str, Any], payload: Any) -> Any:
    if a.get("series") or not isinstance(payload, dict):
        return payload
    out = {key: value for key, value in payload.items() if key not in REPORT_SERIES}
    drawdown = out.get("drawdown")
    if isinstance(drawdown, dict):
        out["drawdown"] = {key: value for key, value in drawdown.items() if key != "series"}
    return out


TOOLS = [
    Tool(
        "get_guide",
        "Guide to this instance",
        "How to use this Volrix Trade instance, by topic: overview (start here, with the topic list), "
        "strategy_code (the strategy SDK: callbacks, legs, strikes, expiries, stops, exits, Delta), examples "
        "(complete strategies that pass check_strategy_code: NIFTY short straddle, BTC daily straddle, NIFTY "
        "strangle with re-entry, ETH perpetual), create_and_run (check_strategy_code, create_strategy, "
        "start_strategy, autorun, fresh, schedule), accounts_and_markets (segments, which accounts a strategy "
        "may use, testing on the Paper account), instruments (underlyings, expiries, chains, keys, Delta "
        "included), monitoring (logs, legs, P&L, reconcile, paging) and safety (which calls place real "
        "orders). These are this instance's rules.",
        "GET",
        lambda a: f"/api/guide/{a.get('topic') or 'overview'}",
        {"topic": {"type": "string", "enum": list(GUIDE_TOPICS), "description": "Default overview."}},
        read_only=True,
    ),
    Tool(
        "get_overview",
        "Live overview",
        "Every account's and strategy's open, booked and total P&L from entry by currency (live and paper apart), "
        "with day as the part made today, "
        "each strategy's accounts and multipliers, today's legs in compact form, and the problems that need "
        "action now: among them no_price (an open leg's instrument has had no tick for 30 s while its market is "
        "open, so its stop and target checks are paused) and position_mismatch (the broker's net differs from "
        "the legs'). strategies lists only the strategies that run, hold or wait on legs, need attention or have "
        "P&L today (strategies_left_out counts the rest); all_strategies=true lists every one.",
        "GET",
        lambda a: "/api/monitor/summary",
        {"all_strategies": {"type": "boolean", "description": "List every strategy, quiet ones too."}},
        read_only=True,
        shape=overview,
    ),
    Tool(
        "list_strategies",
        "List strategies",
        "Strategies in compact rows, by id: name, kind (paper, live or live_paper, from their accounts), state, "
        "autorun, entries paused, next session, symbol, segment, timeframe, accounts with multipliers, leg counts "
        "and P&L. Returns total, offset, limit and next_offset: pass offset=next_offset for the next page. "
        "state, kind, symbol and search narrow the list. get_strategy has one strategy's full settings and code.",
        "GET",
        lambda a: "/api/strategies",
        {
            "state": {
                "type": "string",
                "enum": ["running", "waiting", "starting", "stopping", "stopped", "crashed"],
                "description": "Only strategies in this state.",
            },
            "kind": {
                "type": "string",
                "enum": ["paper", "live", "live_paper", "none"],
                "description": "paper: only the Paper account; live: only real accounts; live_paper: both; "
                "none: no enabled account.",
            },
            "symbol": {"type": "string", "maxLength": 40, "description": "Only this underlying, e.g. NIFTY or BTC."},
            "search": {
                "type": "string",
                "maxLength": 80,
                "description": "Part of the name (any case), or an exact id.",
            },
            "limit": limit(STRATEGY_PAGE, STRATEGY_CAP),
            "offset": OFFSET,
        },
        read_only=True,
        shape=strategies,
    ),
    Tool(
        "get_strategy",
        "Strategy details",
        "One strategy with its settings and code. timings=N (at most 120) adds its last N minutes' timing, "
        "newest first: ms after the minute's close (received_ms, started_ms, done_ms), and stages and leg "
        "calls as [name, start ms, took ms].",
        "GET",
        lambda a: f"/api/strategies/{a['strategy_id']}",
        {
            **STRATEGY,
            "timings": {
                "type": "integer",
                "minimum": 0,
                "maximum": 120,
                "description": "How many recent minutes' timing to add. Default 0 (none).",
            },
        },
        ("strategy_id",),
        query=lambda a: _clean({"timings": a.get("timings") or None}),
        read_only=True,
    ),
    Tool(
        "get_strategy_logs",
        "Strategy logs",
        "The strategy's log lines, oldest first, each with its id: by default the latest 100. For older lines "
        "pass before_id = the first line's id; for lines newer than ones you have, after_id = the last id.",
        "GET",
        lambda a: f"/api/strategies/{a['strategy_id']}/logs",
        {
            **STRATEGY,
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "description": f"Lines. Default 100, at most {LOG_CAP}: a larger limit returns {LOG_CAP}.",
            },
            "before_id": {"type": "integer", "minimum": 1, "description": "Only lines older than this id."},
            "after_id": {"type": "integer", "minimum": 0, "description": "Only lines newer than this id."},
        },
        ("strategy_id",),
        query=lambda a: _clean(
            {"limit": size(a, 100, LOG_CAP), "before_id": a.get("before_id"), "after_id": a.get("after_id")}
        ),
        read_only=True,
    ),
    Tool(
        "start_strategy",
        "Start strategy",
        "Start a strategy (it waits for the market if closed). With autorun on it runs every trading day of its "
        "schedule until stopped; with autorun off it runs its next session only and then stops by itself. "
        "fresh=true discards its saved state and earlier legs' adoption; otherwise it continues managing its open legs. "
        "With a real account linked it trades real money; with only the Paper account it simulates. "
        "get_guide topic create_and_run has the workflow.",
        "POST",
        lambda a: f"/api/strategies/{a['strategy_id']}/start",
        {**STRATEGY, "fresh": {"type": "boolean"}},
        ("strategy_id",),
        body=lambda a: {"fresh": bool(a.get("fresh"))},
        destructive=True,
    ),
    Tool(
        "stop_strategy",
        "Stop strategy",
        "Stop a strategy. square_off=true also exits all its open legs; otherwise the leg handler keeps protecting them.",
        "POST",
        lambda a: f"/api/strategies/{a['strategy_id']}/stop",
        {**STRATEGY, "square_off": {"type": "boolean"}},
        ("strategy_id",),
        body=lambda a: {"squareoff": bool(a.get("square_off"))},
        destructive=True,
    ),
    Tool(
        "square_off_strategy",
        "Square off strategy",
        "Exit every open leg of one strategy on all its accounts. The strategy keeps running.",
        "POST",
        lambda a: f"/api/strategies/{a['strategy_id']}/squareoff",
        STRATEGY,
        ("strategy_id",),
        destructive=True,
    ),
    Tool(
        "set_strategy_autorun",
        "Set autorun",
        "Autorun on (true): a started strategy runs every trading day of its schedule until stopped. "
        "Off (false): Start runs it for its next session only, then it stops by itself. A running strategy "
        "follows the change from its next minute.",
        "PUT",
        lambda a: f"/api/strategies/{a['strategy_id']}",
        {**STRATEGY, "autorun": {"type": "boolean"}},
        ("strategy_id", "autorun"),
        body=lambda a: {"autorun": bool(a["autorun"])},
        destructive=True,
    ),
    Tool(
        "set_strategy_entries",
        "Pause or resume entries",
        "Pause (paused=true) or resume new entries of a strategy without stopping it; open legs keep their stops.",
        "POST",
        lambda a: f"/api/strategies/{a['strategy_id']}/entries",
        {**STRATEGY, "paused": {"type": "boolean"}},
        ("strategy_id", "paused"),
        body=lambda a: {"paused": bool(a["paused"])},
        destructive=True,
    ),
    Tool(
        "pause_all_entries",
        "Pause or resume all entries",
        "Pause or resume new entries for every running strategy at once.",
        "POST",
        lambda a: "/api/monitor/entries",
        {"paused": {"type": "boolean"}},
        ("paused",),
        body=lambda a: {"paused": bool(a["paused"])},
        destructive=True,
    ),
    Tool(
        "list_strategy_accounts",
        "Strategy accounts",
        "The accounts linked to a strategy with multiplier, enabled flag, login state and open lots.",
        "GET",
        lambda a: f"/api/strategies/{a['strategy_id']}/accounts",
        STRATEGY,
        ("strategy_id",),
        read_only=True,
    ),
    Tool(
        "add_strategy_account",
        "Add account to strategy",
        "Link a broker account to a strategy, also while it runs; it takes part from the next entry.",
        "POST",
        lambda a: f"/api/strategies/{a['strategy_id']}/accounts",
        {**STRATEGY, **ACCOUNT, "multiplier": MULTIPLIER, "leverage": LEVERAGE, "enabled": {"type": "boolean"}},
        ("strategy_id", "account_id"),
        body=_add_account,
        destructive=True,
    ),
    Tool(
        "update_strategy_account",
        "Change account multiplier",
        "Change an account's multiplier, leverage or stop/allow its new entries in a strategy. Applies from the next entry "
        "while it runs, from the next start otherwise; open legs keep their size.",
        "PATCH",
        lambda a: f"/api/strategies/{a['strategy_id']}/accounts/{a['account_id']}",
        {**STRATEGY, **ACCOUNT, "multiplier": MULTIPLIER, "leverage": LEVERAGE, "enabled": {"type": "boolean"}},
        ("strategy_id", "account_id"),
        body=_patch_account,
        destructive=True,
    ),
    Tool(
        "remove_strategy_account",
        "Remove account from strategy",
        "Unlink an account from a strategy. Its open legs stay managed until they close.",
        "DELETE",
        lambda a: f"/api/strategies/{a['strategy_id']}/accounts/{a['account_id']}",
        {**STRATEGY, **ACCOUNT},
        ("strategy_id", "account_id"),
        destructive=True,
    ),
    Tool(
        "list_accounts",
        "Broker accounts",
        "Broker accounts with login state.",
        "GET",
        lambda a: "/api/accounts",
        read_only=True,
    ),
    Tool(
        "get_funds",
        "Funds and margin",
        "Available and used margin per account, read from the brokers.",
        "GET",
        lambda a: "/api/funds",
        read_only=True,
    ),
    Tool(
        "list_legs",
        "Legs (positions)",
        "Strategy legs, newest first, in compact rows: instrument, side, lots, state, entry and exit, stop and "
        "target levels, mark and P&L, with each account's fills and P&L. Open legs and today's by default; date "
        "picks another IST day. Returns total, offset, limit and next_offset: pass offset=next_offset for the "
        "next page. get_leg has one leg's orders, stops, re-entry and execution settings.",
        "GET",
        lambda a: "/api/legs",
        {
            "status": {"type": "string", "enum": ["open", "closed", "all"]},
            "strategy_id": STRATEGY_REF,
            "date": {**DATE, "description": "Legs of this IST day instead of today's."},
            "limit": limit(LEG_PAGE, LEG_CAP),
            "offset": OFFSET,
        },
        query=lambda a: _clean(
            {
                "status": a.get("status"),
                "strategy_id": None if a.get("strategy_id") is None else str(a["strategy_id"]),
                "date": a.get("date"),
                "limit": min(2000, size(a, *LEGS) + 1),
                "offset": a.get("offset") or None,
            }
        ),
        shape=leg_view,
        read_only=True,
    ),
    Tool(
        "exit_leg",
        "Exit leg",
        "Exit one leg on all its accounts.",
        "POST",
        lambda a: f"/api/legs/{a['uid']}/exit",
        {**LEG, "remark": NOTE},
        ("uid",),
        body=lambda a: _clean({"remark": a.get("remark")}),
        destructive=True,
    ),
    Tool(
        "exit_leg_account",
        "Exit leg on one account",
        "Exit one leg on one account only.",
        "POST",
        lambda a: f"/api/legs/{a['uid']}/accounts/{a['account_id']}/exit",
        {**LEG, **ACCOUNT},
        ("uid", "account_id"),
        destructive=True,
    ),
    Tool(
        "square_off_account",
        "Square off account",
        "Exit every open strategy leg on one account, across all strategies.",
        "POST",
        lambda a: f"/api/accounts/{a['account_id']}/squareoff",
        ACCOUNT,
        ("account_id",),
        destructive=True,
    ),
    Tool(
        "square_off_everything",
        "Kill switch: square off everything",
        "The kill switch. Pauses new entries for every running strategy and exits every open leg on every account "
        "at market. stop_strategies=true also stops every running strategy afterwards. Needs confirm=true.",
        "POST",
        lambda a: "/api/monitor/squareoff-all",
        {"confirm": {"type": "boolean"}, "stop_strategies": {"type": "boolean"}},
        ("confirm",),
        body=lambda a: {"confirm": bool(a.get("confirm")), "stop_strategies": bool(a.get("stop_strategies"))},
        destructive=True,
    ),
    Tool(
        "bulk_accounts",
        "Act on several broker accounts",
        "Log in (automatically, where the account allows it), check the session, log out, turn orders off or turn "
        "them on for several broker accounts in one call, one after another. Accounts already in that state, or "
        "needing a login on the broker's page, are skipped with the reason. A logout refused because a strategy or "
        "leg uses the account has needs_force; send it again with force=true only after the user agrees.",
        "POST",
        lambda a: "/api/accounts/bulk",
        {
            "action": {"type": "string", "enum": ["login", "check_session", "logout", "disable", "enable"]},
            "account_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 200},
            "force": {"type": "boolean"},
        },
        ("action", "account_ids"),
        body=lambda a: {
            "action": a["action"],
            "account_ids": a["account_ids"],
            "force": bool(a.get("force")),
        },
        destructive=True,
    ),
    Tool(
        "kill_switch",
        "Kill switch",
        "Stop trading on every account (account_ids empty) or on chosen ones. A strategy whose enabled accounts are "
        "all chosen is stopped; one that also trades on other accounts stops taking new entries on the chosen ones "
        "and keeps running elsewhere. action stop_squareoff (default) also exits every open leg on the chosen "
        "accounts at market; stop leaves them protected by their stops. Without confirm it changes nothing and "
        "returns the plan (accounts, strategies to stop, entries to turn off, legs to exit); with confirm=true it "
        "acts and adds result.",
        "POST",
        lambda a: "/api/monitor/kill-switch",
        {
            "action": {"type": "string", "enum": ["stop", "stop_squareoff"]},
            "account_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "The broker accounts; empty or missing means every account.",
            },
            "confirm": {"type": "boolean"},
        },
        body=lambda a: {
            "action": a.get("action") or "stop_squareoff",
            "account_ids": a.get("account_ids") or [],
            "confirm": bool(a.get("confirm")),
        },
        destructive=True,
    ),
    Tool(
        "run_strategies",
        "Act on several strategies",
        "Start, stop, stop and square off, pause entries or resume entries on several strategies in one call. "
        "Strategies already in the asked state are skipped with the reason; each one gets its own result "
        "(done, skipped or failed with the reason). stop_squareoff exits every open leg at market.",
        "POST",
        lambda a: "/api/strategies/bulk",
        {
            "action": {"type": "string", "enum": ["start", "stop", "stop_squareoff", "pause", "resume"]},
            "strategy_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 200},
            "fresh": {
                "type": "boolean",
                "description": "start only: discard saved state, as in start_strategy.",
            },
        },
        ("action", "strategy_ids"),
        body=lambda a: {
            "action": a["action"],
            "strategy_ids": a["strategy_ids"],
            "fresh": bool(a.get("fresh")),
        },
        destructive=True,
    ),
    Tool(
        "get_leg",
        "Leg details",
        "One leg with its rules, per-account fills and state, events and the engine's orders.",
        "GET",
        lambda a: f"/api/legs/{a['uid']}",
        LEG,
        ("uid",),
        read_only=True,
    ),
    Tool(
        "modify_leg",
        "Move a leg's stop or target",
        "Set a leg's stop-loss (what=SL) or target to a price; a resting broker stop order moves with it. "
        "A stop looser than the current one is refused unless force=true. index picks the rule when there are several.",
        "POST",
        lambda a: f"/api/legs/{a['uid']}/modify",
        {
            **LEG,
            "what": {"type": "string", "enum": ["SL", "target"]},
            "value": {"type": "number", "minimum": 0},
            "index": {"type": "integer", "minimum": 0},
            "force": {"type": "boolean"},
        },
        ("uid", "what", "value"),
        body=lambda a: {
            "what": a["what"],
            "value": a["value"],
            "index": a.get("index") or 0,
            "force": bool(a.get("force")),
        },
        destructive=True,
    ),
    Tool(
        "partial_exit_leg",
        "Exit part of a leg",
        "Exit some lots of a leg on all its accounts.",
        "POST",
        lambda a: f"/api/legs/{a['uid']}/partial-exit",
        {**LEG, "lots": {"type": "integer", "minimum": 1}, "remark": NOTE},
        ("uid", "lots"),
        body=lambda a: _clean({"lots": a["lots"], "remark": a.get("remark")}),
        destructive=True,
    ),
    Tool(
        "mark_leg_flat",
        "Mark a leg flat on one account",
        "Record that a leg's position on one account was closed outside Volrix (at the broker, auto square-off, "
        "liquidation). Cancels the account's working orders for the leg, including a resting stop; nothing new is "
        "placed. price is the exit price if known.",
        "POST",
        lambda a: _account_path("flat", a),
        {**LEG, **ACCOUNT, "price": {"type": "number", "exclusiveMinimum": 0}},
        ("uid", "account_id"),
        body=lambda a: _clean({"price": a.get("price")}),
        destructive=True,
    ),
    Tool(
        "retry_leg_entry",
        "Retry a leg's entry on one account",
        "Place a failed entry again on one account. The strategy must be running.",
        "POST",
        lambda a: _account_path("retry", a),
        {**LEG, **ACCOUNT},
        ("uid", "account_id"),
        destructive=True,
    ),
    Tool(
        "place_leg_stop_order",
        "Place a leg's broker stop",
        "Place the leg's stop-loss order at the broker on one account (when broker stop orders are on and none rests).",
        "POST",
        lambda a: _account_path("stop", a),
        {**LEG, **ACCOUNT},
        ("uid", "account_id"),
        destructive=True,
    ),
    Tool(
        "get_reconcile",
        "Broker against Volrix",
        "For one account (account_id) or all: the broker's positions and order book for an IST day next to "
        "Volrix's orders and open legs, with a verdict per instrument (match, differs, broker_only, volrix_only) "
        "and the problems found. fresh=true reads the broker now instead of a reading up to a few seconds old.",
        "GET",
        lambda a: f"/api/accounts/{a['account_id']}/reconcile" if a.get("account_id") is not None else "/api/reconcile",
        {**ACCOUNT, "date": DATE, "fresh": {"type": "boolean"}},
        query=lambda a: _clean({"date": a.get("date"), "max_age_ms": 0 if a.get("fresh") else None}),
        read_only=True,
    ),
    Tool(
        "get_pnl_today",
        "P&L by day",
        "The P&L on one day (default the latest day with data) in total, per strategy and per account: close, booked, "
        "open, high and low. From entry unless count_from is today.",
        "GET",
        lambda a: "/api/pnl/today",
        {"mode": MODE, "currency": CURRENCY, "date": DATE, "count_from": COUNT_FROM},
        query=lambda a: _clean(
            {
                "mode": a.get("mode"),
                "currency": a.get("currency"),
                "date": a.get("date"),
                "count_from": a.get("count_from") or "entry",
            }
        ),
        read_only=True,
    ),
    Tool(
        "get_pnl_series",
        "MTM series",
        "The MTM (total P&L) over time as OHLC bars with booked and open P&L, for everything, one account, "
        "one strategy or one strategy on one account. Default: today, 15-minute bars. run_id limits it to one run, "
        "which always counts from its start.",
        "GET",
        lambda a: "/api/pnl/series",
        {
            "scope": {"type": "string", "enum": ["all", "account", "strategy", "strategy_account"]},
            "mode": MODE,
            "currency": CURRENCY,
            "interval": {"type": "string", "enum": ["1m", "3m", "5m", "15m", "30m", "1h", "1d"]},
            "strategy_id": _id("strategy"),
            **ACCOUNT,
            "from": {"type": "string", "description": "IST day YYYY-MM-DD, a timestamp, or all."},
            "to": {"type": "string", "description": "IST day YYYY-MM-DD or a timestamp; default today."},
            "days": {
                "type": "integer",
                "minimum": 1,
                "description": "The last N days with any recorded P&L, always ending on to (without from); 1 is to's day.",
            },
            "run_id": {"type": "string"},
            "count_from": COUNT_FROM,
        },
        query=lambda a: _clean(
            {
                "scope": a.get("scope"),
                "mode": a.get("mode"),
                "currency": a.get("currency"),
                "interval": a.get("interval") or "15m",
                "strategy_id": a.get("strategy_id"),
                "account_id": a.get("account_id"),
                "from": a.get("from"),
                "to": a.get("to"),
                "days": a.get("days"),
                "run_id": a.get("run_id"),
                "count_from": a.get("count_from") or "entry",
            }
        ),
        read_only=True,
    ),
    Tool(
        "get_performance_report",
        "Performance report",
        "Metrics of the trade book (closed legs × accounts) for everything, one strategy and/or one "
        "account: P&L, win rate, drawdown, Sharpe and the rest, charges, best and worst days and contribution by "
        "account and strategy. basis net (after charges, default) or gross. exclude adds listed charges back as a "
        "what-if. capital (else the saved one) enables return-based metrics. series=true adds the day-wise, "
        "trade-wise and drawdown series.",
        "GET",
        lambda a: "/api/performance/report",
        {
            "strategy_id": _id("strategy"),
            **ACCOUNT,
            "mode": MODE,
            "currency": CURRENCY,
            "basis": {"type": "string", "enum": ["net", "gross"]},
            "start": DATE,
            "end": DATE,
            "capital": {"type": "number", "minimum": 0},
            "exclude": {"type": "array", "items": {"type": "string", "enum": CHARGES}},
            "series": {"type": "boolean"},
        },
        query=lambda a: _clean(
            {
                "strategy_id": a.get("strategy_id"),
                "account_id": a.get("account_id"),
                "mode": a.get("mode"),
                "currency": a.get("currency"),
                "basis": a.get("basis"),
                "start": a.get("start"),
                "end": a.get("end"),
                "capital": a.get("capital"),
                "exclude": _joined(a.get("exclude")),
            }
        ),
        read_only=True,
        shape=_report,
    ),
    Tool(
        "list_trades",
        "Trade book",
        "Closed trades, newest first, in compact rows: one per leg and account, with fills, times, exit reason, "
        "gross P&L, transaction cost, net P&L and the reconciliation status against the engine's and the "
        "broker's orders. Returns total, offset, limit and next_offset: pass offset=next_offset for the next "
        "page; strategy_id, account_id, mode, start and end narrow it. get_trade has one trade's full charges "
        "and reconciliation detail; get_performance_report has the totals.",
        "GET",
        lambda a: "/api/performance/trades",
        {
            "strategy_id": _id("strategy"),
            **ACCOUNT,
            "mode": MODE,
            "currency": CURRENCY,
            "start": DATE,
            "end": DATE,
            "limit": limit(TRADE_PAGE, TRADE_CAP, 2000),
            "offset": OFFSET,
        },
        query=lambda a: _clean(
            {
                "strategy_id": a.get("strategy_id"),
                "account_id": a.get("account_id"),
                "mode": a.get("mode"),
                "currency": a.get("currency"),
                "start": a.get("start"),
                "end": a.get("end"),
                "limit": min(2000, size(a, *TRADES) + 1),
                "offset": a.get("offset") or None,
            }
        ),
        read_only=True,
        shape=trades,
    ),
    Tool(
        "get_trade",
        "Trade detail",
        "One closed trade with its full charges breakdown and reconciliation detail.",
        "GET",
        lambda a: f"/api/performance/trades/{a['trade_id']}",
        {"trade_id": _id("trade"), "currency": CURRENCY},
        ("trade_id",),
        query=lambda a: _clean({"currency": a.get("currency")}),
        read_only=True,
    ),
    Tool(
        "build_trade_book",
        "Build the trade book",
        "Turn closed legs into trades now (it also runs after each market and before the open). "
        "rebuild=true builds every trade again, apart from exits entered by hand.",
        "POST",
        lambda a: "/api/performance/build",
        {"rebuild": {"type": "boolean"}},
        body=lambda a: {"rebuild": bool(a.get("rebuild"))},
    ),
    Tool(
        "set_report_capital",
        "Set report capital",
        "Save the capital that return-based metrics use for one scope (strategy, account, mode, currency). "
        "capital 0 or empty removes it.",
        "PUT",
        lambda a: "/api/performance/capital",
        {
            "strategy_id": _id("strategy"),
            **ACCOUNT,
            "mode": MODE,
            "currency": CURRENCY,
            "capital": {"type": "number", "minimum": 0},
        },
        body=lambda a: _clean(
            {
                "strategy_id": a.get("strategy_id"),
                "account_id": a.get("account_id"),
                "mode": a.get("mode") or "live",
                "currency": a.get("currency") or "INR",
                "capital": a.get("capital"),
            }
        ),
    ),
    Tool(
        "list_brokerage_plans",
        "Brokerage plans",
        "Each account's brokerage plan used for trade charges: per order, per lot or a percent of turnover.",
        "GET",
        lambda a: "/api/performance/brokerage",
        read_only=True,
    ),
    Tool(
        "set_brokerage_plan",
        "Set brokerage plan",
        "Set an account's brokerage: method order (rate per executed order), lot (rate per lot) or percent "
        "(percent of turnover). Its trades are repriced.",
        "PUT",
        lambda a: f"/api/performance/brokerage/{a['account_id']}",
        {
            **ACCOUNT,
            "method": {"type": "string", "enum": ["order", "lot", "percent"]},
            "rate": {"type": "number", "minimum": 0},
            "percent": {"type": "number", "minimum": 0},
        },
        ("account_id", "method"),
        body=lambda a: _clean({"method": a["method"], "rate": a.get("rate"), "percent": a.get("percent")}),
    ),
    Tool(
        "list_unattended_trades",
        "Unattended positions",
        "Positions Volrix no longer manages (the leg ended but the account wasn't flat) and the ones whose exit was "
        "entered by hand, with a suggested exit time.",
        "GET",
        lambda a: "/api/performance/unattended",
        read_only=True,
    ),
    Tool(
        "enter_manual_exit",
        "Enter an exit by hand",
        "Record (or edit) the exit of an unattended position for the trade book. Bookkeeping only: no order is placed.",
        "PUT",
        lambda a: f"/api/performance/unattended/{a['uid']}/{a['account_id']}",
        {
            **LEG,
            **ACCOUNT,
            "exit_price": {"type": "number", "exclusiveMinimum": 0},
            "exit_at": {"type": "string", "format": "date-time"},
            "note": NOTE,
        },
        ("uid", "account_id", "exit_price"),
        body=lambda a: _clean(
            {"exit_price": a["exit_price"], "exit_at": a.get("exit_at"), "note": a.get("note")}
        ),
    ),
    Tool(
        "remove_manual_exit",
        "Remove an exit entered by hand",
        "Remove a hand-entered exit, which lists the position as unattended again.",
        "DELETE",
        lambda a: f"/api/performance/unattended/{a['uid']}/{a['account_id']}",
        {**LEG, **ACCOUNT},
        ("uid", "account_id"),
        destructive=True,
    ),
    Tool(
        "get_strategy_schedule",
        "Strategy schedule",
        "Which strategies run on each day (default 7 days from today), with market hours, holidays, expiries and "
        "events. Each day lists in runs the ids of the strategies that run by their rule, and in entries the "
        "others with the reason (skipped, changed for that day, noted). strategy_id narrows it to one strategy; "
        "jobs=true adds the day's data and login jobs.",
        "GET",
        lambda a: "/api/calendar/strategies",
        {
            "start": {**DATE, "description": "First day. Default today."},
            "days": {"type": "integer", "minimum": 1, "maximum": 31, "description": "Days. Default 7."},
            "strategy_id": {"type": "integer", "description": "Only this strategy."},
            "jobs": {"type": "boolean", "description": "Add each day's jobs."},
        },
        query=lambda a: _clean({"start": a.get("start"), "days": a.get("days") or 7}),
        read_only=True,
        shape=schedule,
    ),
    Tool(
        "set_strategy_day",
        "Skip or add a day",
        "Skip a date a running strategy would trade (skip), add one it wouldn't (run), or undo (clear).",
        "PUT",
        lambda a: f"/api/calendar/strategies/{a['strategy_id']}/{a['date']}",
        {**STRATEGY, "date": DATE, "action": DAY_ACTION, "note": NOTE},
        ("strategy_id", "date", "action"),
        body=lambda a: {"action": a["action"], "note": a.get("note") or ""},
        destructive=True,
    ),
    Tool(
        "set_strategy_days",
        "Set many dates of a strategy",
        "Run, skip or clear (back to its run days) many dates of one strategy at once, today or later.",
        "PUT",
        lambda a: f"/api/calendar/strategies/{a['strategy_id']}/days",
        {
            **STRATEGY,
            "changes": {
                "type": "array",
                "maxItems": 400,
                "items": {
                    "type": "object",
                    "properties": {"day": DATE, "action": DAY_ACTION, "note": NOTE},
                    "required": ["day", "action"],
                    "additionalProperties": False,
                },
            },
        },
        ("strategy_id", "changes"),
        body=lambda a: {"changes": a["changes"]},
        destructive=True,
    ),
    Tool(
        "set_day_for_strategies",
        "Run or skip a day for many strategies",
        "Run, skip or clear one date for many strategies at once (all of them when strategy_ids is empty), "
        "e.g. skip every strategy on budget day.",
        "PUT",
        lambda a: f"/api/calendar/strategies/day/{a['date']}",
        {
            "date": DATE,
            "action": DAY_ACTION,
            "strategy_ids": {"type": "array", "items": {"type": "integer"}},
            "note": NOTE,
        },
        ("date", "action"),
        body=lambda a: {
            "action": a["action"],
            "strategy_ids": a.get("strategy_ids") or [],
            "note": a.get("note") or "",
        },
        destructive=True,
    ),
    Tool(
        "preview_strategy_schedule",
        "Preview run days",
        "A strategy's next days (default 35) under its run days and under another rule: by all (every trading day), "
        "days (weekdays, Monday 0) or dte (days to expiry; not for Delta). Each day shows the plan under both. "
        "To apply a rule to a stopped strategy, update it in the strategy's settings; for a running one, write the "
        "differences as dates with set_strategy_days.",
        "GET",
        lambda a: f"/api/calendar/strategies/{a['strategy_id']}/preview",
        {
            **STRATEGY,
            "by": {"type": "string", "enum": ["all", "days", "dte"]},
            "values": {"type": "array", "items": {"type": "integer", "minimum": 0}},
            "start": DATE,
            "days": {"type": "integer", "minimum": 1, "maximum": 92},
        },
        ("strategy_id",),
        query=lambda a: _clean(
            {
                "by": a.get("by"),
                "values": _joined(a.get("values")),
                "start": a.get("start"),
                "days": a.get("days"),
            }
        ),
        read_only=True,
    ),
    Tool(
        "get_market_day",
        "Market day",
        "A date's sessions per segment, what the Volrix calendar says, and your change.",
        "GET",
        lambda a: f"/api/calendar/days/{a['date']}",
        {"date": {"type": "string", "format": "date"}},
        ("date",),
        read_only=True,
    ),
    Tool(
        "list_updates",
        "Updates",
        "Notifications, newest first: logins, orders, strategy changes, errors. Returns items and next_before: "
        "pass before=next_before for older ones. level, category, unread and account_id narrow them.",
        "GET",
        lambda a: "/api/updates",
        {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": f"Items. Default 20, at most {UPDATE_CAP}: a larger limit returns {UPDATE_CAP} and "
                "next_before.",
            },
            "before": {"type": "integer", "minimum": 1, "description": "Only items older than this id: next_before."},
            "level": {"type": "string", "enum": ["info", "warning", "error", "critical"]},
            "category": {
                "type": "string",
                "enum": [
                    "calendar",
                    "history",
                    "instruments",
                    "login",
                    "network",
                    "orders",
                    "security",
                    "strategies",
                    "streams",
                    "system",
                ],
            },
            "unread": {"type": "boolean", "description": "Only unread items."},
            "account_id": _id("broker account"),
        },
        query=lambda a: _clean(
            {
                "limit": size(a, 20, UPDATE_CAP),
                "before": a.get("before"),
                "level": a.get("level"),
                "category": a.get("category"),
                "unread": a.get("unread") or None,
                "account_id": a.get("account_id"),
            }
        ),
        read_only=True,
    ),
]
BY_NAME = {tool.name: tool for tool in TOOLS}
TOOL_INPUT_SCHEMAS = {tool.name: tool.schema()["inputSchema"] for tool in TOOLS}


def _result(id_: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _raw_json(payload: Any) -> str:
    return json.dumps(payload, default=str, ensure_ascii=False)


def _json(payload: Any) -> str:
    return clean(_raw_json(payload))


def _brief(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    kept: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, str):
            kept[key] = item if len(item) <= MAX_FIELD_TEXT else item[:MAX_FIELD_TEXT] + "…"
        elif isinstance(item, (dict, list)):
            if len(_raw_json(item)) <= MAX_FIELD_JSON:
                kept[key] = item
        else:
            kept[key] = item
    return kept


def _fitted(payload: Any) -> str:
    if isinstance(payload, list):
        items, frame, slot = payload, {}, "items"
    else:
        lists = [key for key, value in payload.items() if isinstance(value, list)] if isinstance(payload, dict) else []
        if not lists:
            return _raw_json({"result": _brief(payload), "fields_left_out": True, "note": LONG_NOTE})
        slot = max(lists, key=lambda key: len(_raw_json(payload[key])))
        items, frame = payload[slot], {key: value for key, value in _brief(payload).items() if key != slot}
    items = [_brief(item) for item in items]
    shown = len(items)
    while True:
        text = _raw_json(
            {
                **frame,
                slot: items[:shown],
                "list_total": len(items),
                "list_shown": shown,
                "fields_left_out": True,
                "note": LONG_NOTE,
            }
        )
        if len(text) <= MAX_TEXT or shown == 0:
            return text
        shown = min(shown * MAX_TEXT // len(text), shown - 1)


def _text(payload: Any) -> str:
    if isinstance(payload, str):
        text = clean(payload)
        return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + " …(truncated)"
    text = clean(_raw_json(payload))
    return text if len(text) <= MAX_TEXT else clean(_fitted(payload))


def _ok(payload: Any) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": _text(payload)}, {"type": "text", "text": STRATEGY_NOTE}],
        "isError": False,
    }


def route_tools(app: Any) -> dict[str, tuple[Route, Shape]]:
    cached = getattr(app.state, "mcp_routes", None)
    if cached is not None:
        return cached
    with _ROUTES_LOCK:
        cached = getattr(app.state, "mcp_routes", None)
        if cached is not None:
            return cached
        spec = app.openapi()
        found: dict[str, tuple[Route, Shape]] = {}
        for route in ROUTES:
            shape = shape_of(spec, route)
            if shape is not None:
                view = ROUTE_VIEWS.get(route.name)
                hints = ROUTE_HINTS.get(route.name, {})
                if view is not None or hints:
                    properties = dict(shape.schema["properties"])
                    for key, hint in hints.items():
                        if key in properties:
                            properties[key] = {**properties[key], **hint}
                    properties.update(view.properties if view is not None else {})
                    shape = replace(shape, schema={**shape.schema, "properties": properties})
                drop_bad_patterns(shape.schema, route.name)
                found[route.name] = (route, shape)
        app.state.mcp_routes = found
        return found


def route_schema(route: Route, shape: Shape) -> dict[str, Any]:
    return {
        "name": route.name,
        "title": route.title,
        "description": route.description,
        "inputSchema": shape.schema,
        "annotations": {
            "title": route.title,
            "readOnlyHint": route.read_only,
            "destructiveHint": route.destructive,
            "openWorldHint": route.name in OUTSIDE,
        },
    }


def tool_list(app: Any) -> list[dict[str, Any]]:
    return (
        [tool.schema() for tool in TOOLS]
        + [route_schema(route, shape) for route, shape in route_tools(app).values()]
        + [dict(schema) for schema in discovery.SCHEMAS]
    )


def catalog(app: Any, read_only: bool = False) -> discovery.Catalog:
    if read_only:
        return discovery.cached(app, "mcp:read", lambda: [tool for tool in tool_list(app) if looks_only(tool)])
    return discovery.cached(app, "mcp", lambda: tool_list(app))


def server_info(app: Any) -> dict[str, Any]:
    return {**SERVER_INFO, "version": discovery.app_version(app) or SERVER_INFO["version"]}


def looks_only(schema: dict[str, Any]) -> bool:
    notes = schema.get("annotations") or {}
    return notes.get("readOnlyHint") is True and notes.get("destructiveHint") is not True


def _failed(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": _text(text)}], "isError": True}


class Refused(Exception):
    pass


def _shape(path: str) -> str:
    return PLACEHOLDER.sub("{}", path)


def _streams(route: Any) -> bool:
    if getattr(route, "is_sse_stream", False) is True:
        return True
    response_class = getattr(route, "response_class", None)
    response_class = getattr(response_class, "value", response_class)
    if getattr(response_class, "media_type", None) == "text/event-stream":
        return True
    if isinstance(response_class, type) and any(kind in cls.__name__ for cls in response_class.__mro__ for kind in STREAMING):
        return True
    returns = getattr(getattr(route, "endpoint", None), "__annotations__", {}).get("return")
    name = returns if isinstance(returns, str) else getattr(returns, "__name__", "")
    return any(kind in name for kind in STREAMING)


def _covers(want: str, other: str) -> bool:
    mine, theirs = want.split("/"), other.split("/")
    if len(mine) != len(theirs):
        return False
    return all(a == b or (a != "{}" and b == "{}") for a, b in zip(mine, theirs, strict=True))


def _routes_by_method(app: Any) -> tuple[dict[str, list[Any]], list[Any]]:
    routes = app.router.routes
    stamp = (len(routes), id(routes[-1]) if routes else 0)
    cached = getattr(app.state, "mcp_routes_by_method", None)
    if cached is not None and cached[0] == stamp:
        return cached[1], cached[2]
    flatten = getattr(fastapi_routing, "iter_route_contexts", None)
    flat = list(flatten(routes)) if flatten else list(routes)
    grouped: dict[str, list[Any]] = {}
    any_method: list[Any] = []
    for route in flat:
        methods = getattr(route, "methods", None)
        if methods:
            for m in methods:
                grouped.setdefault(m.upper(), []).append(route)
        else:
            any_method.append(route)
    app.state.mcp_routes_by_method = (stamp, grouped, any_method)
    return grouped, any_method


def _flat_routes(app: Any) -> list[Any]:
    grouped, any_method = _routes_by_method(app)
    seen: set[int] = set()
    out: list[Any] = []
    for bucket in (*grouped.values(), any_method):
        for route in bucket:
            if id(route) not in seen:
                seen.add(id(route))
                out.append(route)
    return out


def endpoints(app: Any, method: str, path: str) -> list[Any]:
    upper = method.upper()
    scope = {"type": "http", "method": upper, "path": unquote(path), "root_path": "", "headers": []}
    grouped, any_method = _routes_by_method(app)
    candidates = grouped.get(upper, ())
    found = [route for route in candidates if route.matches(scope)[0] is Match.FULL]
    if any_method:
        found.extend(route for route in any_method if route.matches(scope)[0] is Match.FULL)
    return found


def _check_request(app: Any, method: str, path: str, template: str) -> None:
    if "?" in path or "#" in path or any(part in (".", "..") for part in path.split("/")):
        raise Refused("An argument isn't a valid id.")
    found = endpoints(app, method, path)
    want = _shape(template)
    shapes = [_shape(getattr(route, "path", None) or "") for route in found]
    if want not in shapes or not all(_covers(want, other) for other in shapes):
        raise Refused("An argument doesn't fit this tool's address.")
    if any(_streams(route) for route in found):
        raise Refused("This tool can't call a streaming endpoint.")


@dataclass(frozen=True)
class Prepared:
    method: str
    path: str
    query: dict[str, Any] | None
    body: Any
    template: str
    read_only: bool
    shape: Callable[[Any], Any] | None = None


def _encode_query(query: dict[str, Any] | None) -> bytes:
    if not query:
        return b""
    pairs: list[tuple[str, str]] = []
    for key, value in query.items():
        if value is None:
            continue
        if isinstance(value, bool):
            pairs.append((key, "true" if value else "false"))
        elif isinstance(value, list | tuple):
            for item in value:
                pairs.append((key, "true" if item is True else "false" if item is False else str(item)))
        else:
            pairs.append((key, str(value)))
    return urlencode(pairs).encode("ascii")


async def _asgi_send(
    app: Any,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None,
    body: Any,
    headers: dict[str, str],
    extra_scope: dict[str, Any],
) -> tuple[int, bytes]:
    raw_body = b"" if body is None else json.dumps(body, default=str, ensure_ascii=False).encode("utf-8")
    raw_headers: list[tuple[bytes, bytes]] = [(b"host", b"volrix.internal")]
    for key, value in headers.items():
        raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
    if body is not None:
        raw_headers.append((b"content-type", b"application/json"))
        raw_headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": unquote(path),
        "raw_path": path.encode("ascii"),
        "query_string": _encode_query(query),
        "root_path": "",
        "headers": raw_headers,
        "client": ("127.0.0.1", 0),
        "server": ("volrix.internal", 80),
        **extra_scope,
    }
    sent_request = False

    async def receive() -> dict[str, Any]:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    chunks: list[bytes] = []

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        kind = message.get("type")
        if kind == "http.response.start":
            status_code = int(message["status"])
        elif kind == "http.response.body":
            chunk = message.get("body")
            if chunk:
                chunks.append(chunk)

    await app(scope, receive, send)
    return status_code, b"".join(chunks)


async def _send(caller: Caller, ready: Prepared, *, checked: bool = False) -> tuple[int, Any]:
    if not checked:
        _check_request(caller.app, ready.method, ready.path, ready.template)
    extra_scope: dict[str, Any] = {}
    if ready.read_only:
        extra_scope[READ_TOOL_CALL] = True
    if caller.owner:
        extra_scope[INTERNAL_OWNER] = True
    if caller.user is not None:
        extra_scope[INTERNAL_AUTH] = (caller.user, caller.scope)
    request = _asgi_send(
        caller.app,
        ready.method,
        ready.path,
        query=ready.query,
        body=ready.body,
        headers=caller.headers,
        extra_scope=extra_scope,
    )
    if ready.read_only:
        try:
            status_code, content = await asyncio.wait_for(request, CALL_TIMEOUT)
        except TimeoutError:
            return 504, {"detail": f"The call took longer than {CALL_TIMEOUT} s."}
    else:
        status_code, content = await request
    try:
        payload = json.loads(content) if content else {"ok": True}
    except ValueError:
        payload = content.decode("utf-8", errors="replace")
    return status_code, payload


def _http_error(code: int, payload: Any) -> dict[str, Any]:
    detail = payload.get("detail") if isinstance(payload, dict) else payload
    extra = {k: v for k, v in payload.items() if k != "detail"} if isinstance(payload, dict) else {}
    if is_envelope(payload):
        error = payload["error"] if isinstance(payload["error"], dict) else {}
        if detail is None:
            detail = payload.get("message")
        if error.get("said"):
            detail = f"{detail} {error['said']}"
        extra = {k: v for k, v in extra.items() if k not in ENVELOPE_KEYS}
    return _failed(f"HTTP {code}: {detail}" + (f" {json.dumps(extra, default=str)}" if extra else ""))


def _quoted(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        **arguments,
        **{
            key: quote(str(value), safe="")
            for key, value in arguments.items()
            if value is not None and isinstance(value, str | int) and not isinstance(value, bool)
        },
    }


def _placeholders(arguments: dict[str, Any]) -> dict[str, Any]:
    return {**arguments, **{key: "{" + key + "}" for key, value in arguments.items() if value is not None}}


def _tool_read_only(app: Any, name: str) -> bool | None:
    tool = BY_NAME.get(name)
    if tool is not None:
        return tool.read_only and not tool.destructive
    found = route_tools(app).get(name)
    if found is not None:
        route = found[0]
        return route.read_only and not route.destructive
    return None


def prepare(app: Any, name: str, arguments: dict[str, Any]) -> Prepared | str:
    try:
        return _prepare(app, name, arguments)
    except Refused as exc:
        return str(exc)


def _prepare(app: Any, name: str, arguments: dict[str, Any]) -> Prepared | str:
    tool = BY_NAME.get(name)
    if tool is None:
        found = route_tools(app).get(name)
        if found is None:
            return f"Unknown tool {name}."
        route, shape = found
        missing = [key for key in shape.required if arguments.get(key) is None]
        if missing:
            return f"Missing: {', '.join(missing)}."
        unknown = sorted(set(arguments) - set(shape.schema["properties"]))
        if unknown:
            return f"Unknown argument(s): {', '.join(unknown)}."
        wrong = problems(shape.schema, arguments)
        if wrong:
            return " ".join(wrong)
        view = ROUTE_VIEWS.get(name)
        sent = {key: value for key, value in arguments.items() if view is None or key not in view.local}
        path, query, body = request_of(route, shape, sent)
        if view is not None and view.query is not None:
            query = view.query(arguments, query)
        view_shape = view.shape if view is not None else None
        ready = Prepared(
            route.method,
            path,
            query,
            body,
            route.path,
            route.read_only and not route.destructive,
            (lambda payload: view_shape(arguments, payload)) if view_shape is not None else None,
        )
    else:
        missing = [key for key in tool.required if arguments.get(key) is None]
        if missing:
            return f"Missing: {', '.join(missing)}."
        wrong = problems(TOOL_INPUT_SCHEMAS[tool.name], arguments)
        if wrong:
            return " ".join(wrong)
        if tool.name == "set_strategy_day" and arguments.get("action") == "clear":
            method, body = "DELETE", None
        else:
            method, body = tool.method, tool.body(arguments) if tool.body else None
        shape = tool.shape
        ready = Prepared(
            method,
            tool.path(_quoted(arguments)),
            tool.query(arguments) if tool.query else None,
            body,
            tool.path(_placeholders(arguments)),
            tool.read_only and not tool.destructive,
            (lambda payload: shape(arguments, payload)) if shape is not None else None,
        )
    _check_request(app, ready.method, ready.path, ready.template)
    return ready


async def execute_prepared(caller: Caller, ready: Prepared) -> dict[str, Any]:
    if caller.read_only and not ready.read_only:
        return _failed(READ_ONLY_TOKEN)
    try:
        code, payload = await _send(caller, ready, checked=True)
    except Refused as exc:
        return _failed(str(exc))
    if code >= 400:
        return _http_error(code, payload)
    payload = unwrap(payload)
    if ready.shape is not None:
        payload = ready.shape(payload)
    return _ok(payload)


async def call_tool(caller: Caller, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if caller.read_only and _tool_read_only(caller.app, name) is False:
        return _failed(READ_ONLY_TOKEN)
    ready = prepare(caller.app, name, arguments)
    if isinstance(ready, str):
        return _failed(ready)
    return await execute_prepared(caller, ready)


def listed(id_: Any, found: discovery.Catalog, params: dict[str, Any]) -> dict[str, Any]:
    result = discovery.page(found, params.get("cursor"))
    if isinstance(result, str):
        return _error(id_, -32602, result)
    return _result(id_, result)


async def handle(caller: Caller, message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    id_ = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if id_ is None:
        return None
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return _result(
            id_,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": server_info(caller.app),
                "instructions": f"{INSTRUCTIONS}\n\n{briefing()}",
                "_meta": discovery.meta(catalog(caller.app, caller.read_only)),
            },
        )
    if method == "ping":
        return _result(id_, {"_meta": discovery.meta(catalog(caller.app, caller.read_only))})
    if method == "tools/list":
        return listed(id_, catalog(caller.app, caller.read_only), params)
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(id_, -32602, "arguments must be an object.")
        if name in discovery.NAMES:
            return _result(id_, discovery.call(catalog(caller.app, caller.read_only), name, arguments))
        return _result(id_, await call_tool(caller, name, arguments))
    return _error(id_, -32601, f"Method {method} isn't supported.")


def _batch_is_read(app: Any, item: Any) -> bool:
    if not isinstance(item, dict):
        return True
    if item.get("id") is None:
        return True
    method = item.get("method")
    if method != "tools/call":
        return True
    params = item.get("params") if isinstance(item.get("params"), dict) else {}
    name = str(params.get("name") or "")
    if name in discovery.NAMES:
        return True
    return _tool_read_only(app, name) is not False


async def _handle_batch_item(caller: Caller, item: Any, sem: asyncio.Semaphore | None = None) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return _error(None, -32600, "Invalid request.")
    if sem is None:
        return await handle(caller, item)
    async with sem:
        return await handle(caller, item)


async def _handle_batch(caller: Caller, items: list[Any]) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(BATCH_CONCURRENCY)
    replies: list[dict[str, Any]] = []
    index = 0
    total = len(items)
    while index < total:
        if _batch_is_read(caller.app, items[index]):
            start = index
            while index < total and _batch_is_read(caller.app, items[index]):
                index += 1
            chunk = items[start:index]
            if len(chunk) == 1:
                found = await _handle_batch_item(caller, chunk[0])
                if found is not None:
                    replies.append(found)
            else:
                done = await asyncio.gather(*(_handle_batch_item(caller, item, sem) for item in chunk))
                replies.extend(reply for reply in done if reply is not None)
        else:
            found = await _handle_batch_item(caller, items[index])
            if found is not None:
                replies.append(found)
            index += 1
    return replies


@router.options("", include_in_schema=False)
async def mcp_options() -> Response:
    return Response(status_code=204, headers=PREFLIGHT_HEADERS)


@router.post("")
async def mcp_post(request: Request, user: McpUser) -> Response:
    headers = CORS_HEADERS if token_scope(request) is not None else None
    if not is_json(request.headers):
        return JSONResponse(_error(None, -32700, JSON_ONLY), status_code=415, headers=headers)
    try:
        message = await request.json()
    except ValueError:
        return JSONResponse(_error(None, -32700, "Parse error."), status_code=400, headers=headers)
    caller = Caller.of(request, user)
    if isinstance(message, list):
        if not message:
            return JSONResponse(_error(None, -32600, "Invalid request."), status_code=400, headers=headers)
        replies = await _handle_batch(caller, message)
        return JSONResponse(replies, headers=headers) if replies else Response(status_code=202, headers=headers)
    if not isinstance(message, dict):
        return JSONResponse(_error(None, -32600, "Invalid request."), status_code=400, headers=headers)
    reply = await handle(caller, message)
    if reply is None:
        return Response(status_code=202, headers=headers)
    return JSONResponse(reply, headers=headers)


@router.get("", dependencies=[Depends(AUTH_DEP)])
async def mcp_get(request: Request) -> Response:
    headers = {"Allow": "POST", **(CORS_HEADERS if token_scope(request) is not None else {})}
    return Response(status_code=405, headers=headers)


@router.delete("", dependencies=[Depends(AUTH_DEP)])
async def mcp_delete(request: Request) -> Response:
    headers = CORS_HEADERS if token_scope(request) is not None else None
    return Response(status_code=204, headers=headers)
