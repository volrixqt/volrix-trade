from __future__ import annotations

import ast
import hashlib
import math
from typing import Any

from pydantic import BaseModel

from core.strategies import code_rules
from core.strategies.strategy_code import MAX_CODE_BYTES
from core.trading import leverage as leverage_rules

from ...schemas.strategies import (  # noqa: F401
    DAYS_BY,
    LEVELS_CHECKS,
    PRODUCTS,
    SEGMENTS,
    TIMEFRAMES,
    AccountIn,
    ExecutionIn,
    NotFilledIn,
    OrderStyleIn,
    ParamsIn,
    RetryIn,
    StopOrderIn,
    StrategyIn,
)
from .pnl import PAPER_BROKER

DELTA_SEGMENT = "DELTA_FO"
DELTA_SYMBOLS = {"BTC": "BTC", "ETH": "ETH", "BTCUSD": "BTC", "ETHUSD": "ETH"}
DELTA_BROKER = "delta"
DELTA_PRODUCTS = ("auto", "CARRYFORWARD")
LEVELS_FROM = ("close", "fill")
ORDER_TYPES = ("MARKET", "LIMIT")
BUFFER_TYPES = ("%", "pts")
NOT_FILLED_THEN = ("market", "cancel", "keep")
RETRY_AS = ("same", "market")
ENTRY_GIVE_UP = ("skip", "exit_leg", "stop_account", "squareoff_account")
EXIT_GIVE_UP = ("alert",)
MAX_DELAY = 10
DEFAULT_NOT_FILLED_AFTER = 10
MAX_NOT_FILLED_AFTER = 300
MAX_REPRICE = 20
MAX_CHASE_PCT = 50
MAX_RETRIES = 5
MAX_RETRY_AFTER = 60
MAX_DTE = 60
MAX_NAME = 80
MAX_DESCRIPTION = 2000
MAX_CLASS_NAME = 120
MAX_SYMBOLS = 20


DETECTED_PARAMS = (
    "symbol",
    "symbols",
    "timeframe",
    "intraday",
    "sl_on_high_low",
    "trading_days_by",
    "trading_days",
)
TRADING_DAYS_ALIASES = {"exp": "dte", "day": "days"}


MAX_CODE_PROBLEMS = 10
TOO_DEEP = (
    "The code is nested too deeply to check. Split very long expressions and deeply nested blocks "
    "into smaller steps."
)


def code_sha(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def code_error(code: str | None) -> str | None:
    if code is None or not code.strip():
        return "Paste the strategy code: one class that extends Strategy."
    if len(code.encode()) > MAX_CODE_BYTES:
        return "The code is larger than 400 kB."
    try:
        tree = ast.parse(code)
        unsafe = code_rules.problems(tree)
    except SyntaxError as exc:
        return f"Line {exc.lineno}: {exc.msg.rstrip('.')}."
    except ValueError as exc:
        return str(exc).capitalize().rstrip(".") + "."
    except (RecursionError, MemoryError):
        return TOO_DEEP
    if unsafe:
        return "\n".join(unsafe[:MAX_CODE_PROBLEMS])
    return None


def clean_name(value: str | None, errors: dict[str, str]) -> str:
    name = " ".join((value or "").split())
    if not name:
        errors["name"] = "Enter a name for this strategy."
    elif len(name) > MAX_NAME:
        errors["name"] = f"Use at most {MAX_NAME} characters."
    return name


def clean_description(value: str | None, errors: dict[str, str]) -> str:
    text = (value or "").strip()
    if len(text) > MAX_DESCRIPTION:
        errors["description"] = "Use at most 2,000 characters."
    return text


def clean_class_name(value: str | None, errors: dict[str, str]) -> str | None:
    name = (value or "").strip()
    if not name:
        return None
    if not name.isidentifier() or len(name) > MAX_CLASS_NAME:
        errors["class_name"] = "Use the class's name, like ShortStraddle, or leave it empty."
    return name


def merge_params(stored: dict[str, Any], body: ParamsIn | None) -> ParamsIn:
    if body is None:
        return ParamsIn.model_validate(stored)
    return ParamsIn.model_validate({**stored, **body.model_dump(include=body.model_fields_set)})


def _merge_fields(stored: dict[str, Any], body: BaseModel) -> dict[str, Any]:
    merged = dict(stored)
    for name in body.model_fields_set:
        value = getattr(body, name)
        if isinstance(value, BaseModel):
            given = value.model_dump(include=value.model_fields_set, by_alias=True)
            merged[name] = {**(stored.get(name) or {}), **given}
        else:
            merged[name] = value
    return merged


def _merge_style(stored: dict[str, Any], style: OrderStyleIn) -> dict[str, Any]:
    merged = _merge_fields(stored, style)
    sent_after = "not_filled" in style.model_fields_set and "after" in style.not_filled.model_fields_set
    if "timeout" in style.model_fields_set and not sent_after:
        merged["not_filled"] = {k: v for k, v in (merged.get("not_filled") or {}).items() if k != "after"}
    return merged


def merge_execution(stored: dict[str, Any], body: ExecutionIn | None) -> ExecutionIn:
    if body is None:
        return ExecutionIn.model_validate(stored)
    merged = {**stored, **body.model_dump(include=body.model_fields_set, by_alias=True)}
    for side in ("entry_order", "exit_order"):
        if side in body.model_fields_set:
            merged[side] = _merge_style(stored.get(side) or {}, getattr(body, side))
    if "sl_order" in body.model_fields_set:
        merged["sl_order"] = _merge_fields(stored.get("sl_order") or {}, body.sl_order)
    return ExecutionIn.model_validate(merged)


def new_params(body: ParamsIn | None, detected: dict[str, Any]) -> ParamsIn:
    given = body.model_dump(include=body.model_fields_set) if body is not None else {}
    defaults = {k: detected[k] for k in DETECTED_PARAMS if k in detected and k not in given}
    if isinstance(defaults.get("trading_days_by"), str):
        by = defaults["trading_days_by"].lower()
        defaults["trading_days_by"] = TRADING_DAYS_ALIASES.get(by, by)
    if defaults.get("trading_days_by") == "dte" and isinstance(defaults.get("trading_days"), list):
        defaults["trading_days"] = [abs(v) if isinstance(v, int) else v for v in defaults["trading_days"]]
    if defaults.get("trading_days_by") == "all":
        defaults.pop("trading_days", None)
    try:
        return ParamsIn.model_validate({**defaults, **given})
    except ValueError:
        return ParamsIn.model_validate(given)


def _symbol_ok(symbol: str) -> bool:
    return len(symbol) <= 40 and all(c.isalnum() or c in "&-_." for c in symbol)


def clean_symbols(params: ParamsIn, multi: bool, errors: dict[str, str]) -> list[str]:
    symbols = list(dict.fromkeys(item.strip().upper() for item in params.symbols if item and item.strip()))
    if not multi:
        return []
    if not symbols and params.symbol.strip():
        symbols = [params.symbol.strip().upper()]
    if not symbols:
        errors["params.symbols"] = "A MultiStrategy needs its underlyings, like NIFTY, SENSEX."
    elif len(symbols) > MAX_SYMBOLS:
        errors["params.symbols"] = f"Use at most {MAX_SYMBOLS} underlyings."
    elif not all(_symbol_ok(item) for item in symbols):
        errors["params.symbols"] = "Use the underlyings' names, like NIFTY, SENSEX or CRUDEOIL."
    elif any(item in DELTA_SYMBOLS for item in symbols) or (params.segment or "").upper() == DELTA_SEGMENT:
        errors["params.symbols"] = (
            "There is no MultiStrategy for Delta Exchange: run one strategy per underlying."
        )
    return symbols


def clean_params(params: ParamsIn, errors: dict[str, str], multi: bool = False) -> dict[str, Any]:
    symbols = clean_symbols(params, multi, errors)
    if symbols:
        params = params.model_copy(update={"symbol": symbols[0]})
    symbol = params.symbol.strip().upper()
    if not symbol:
        errors["params.symbol"] = "Enter the underlying, like NIFTY or CRUDEOIL."
    elif not _symbol_ok(symbol):
        errors["params.symbol"] = "Use the underlying's name, like NIFTY or CRUDEOIL."
    segment = (params.segment or "").strip().upper() or None
    if segment is not None and segment not in SEGMENTS:
        errors["params.segment"] = "Choose NSE_FO, BSE_FO, MCX_FO, NSE_EQ or DELTA_FO, or leave it empty."
    coin = DELTA_SYMBOLS.get(symbol)
    if segment == DELTA_SEGMENT and symbol and coin is None and "params.symbol" not in errors:
        errors["params.symbol"] = "Delta Exchange trades only BTC and ETH: enter BTC or ETH."
    elif coin is not None and segment is not None and segment != DELTA_SEGMENT and segment in SEGMENTS:
        errors["params.segment"] = f"{symbol} trades on Delta Exchange: choose DELTA_FO or leave it empty."
    if coin is not None and segment in (None, DELTA_SEGMENT):
        symbol, segment = coin, DELTA_SEGMENT
    if params.timeframe not in TIMEFRAMES:
        errors["params.timeframe"] = "Choose 1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 75, 120 or 240 minutes."
    by = params.trading_days_by
    days = sorted(set(params.trading_days))
    if by not in DAYS_BY:
        errors["params.trading_days_by"] = "Choose all, days or dte."
    elif by == "all":
        days = []
    elif by == "days":
        if not days:
            errors["params.trading_days"] = "Choose at least one weekday."
        elif days[0] < 0 or days[-1] > 6:
            errors["params.trading_days"] = "Use weekday numbers from 0 (Monday) to 6 (Sunday)."
    elif not days:
        errors["params.trading_days"] = "Add at least one days-to-expiry value."
    elif days[0] < 0 or days[-1] > MAX_DTE:
        errors["params.trading_days"] = f"Use days to expiry from 0 to {MAX_DTE}."
    if any(not isinstance(key, str) or not key.isidentifier() for key in params.extra):
        errors["params.extra"] = (
            "Use valid Python names as keys: they become the strategy's keyword arguments."
        )
    return {
        "symbol": symbol,
        "symbols": symbols,
        "segment": segment,
        "timeframe": params.timeframe,
        "intraday": params.intraday,
        "sl_on_high_low": params.sl_on_high_low,
        "wt_on_pos": params.wt_on_pos,
        "trading_days_by": by,
        "trading_days": days,
        "wait_for_greeks": params.wait_for_greeks,
        "extra": params.extra,
    }


def _clean_retry(retry: RetryIn, field: str, is_exit: bool, errors: dict[str, str]) -> dict[str, Any]:
    if not 0 <= retry.retries <= MAX_RETRIES:
        errors[f"{field}.retries"] = f"Use 0 to {MAX_RETRIES} retries."
    if not 1 <= retry.after <= MAX_RETRY_AFTER:
        errors[f"{field}.after"] = f"Wait from 1 to {MAX_RETRY_AFTER} seconds before a retry."
    retry_as = retry.as_.strip().lower()
    if retry_as not in RETRY_AS:
        errors[f"{field}.as"] = "Choose same or market."
    default = EXIT_GIVE_UP[0] if is_exit else ENTRY_GIVE_UP[0]
    then = (retry.then or default).strip().lower()
    if is_exit and then not in EXIT_GIVE_UP:
        errors[f"{field}.then"] = "An exit that keeps failing always needs attention: use alert."
    elif not is_exit and then not in ENTRY_GIVE_UP:
        errors[f"{field}.then"] = "Choose skip, exit_leg, stop_account or squareoff_account."
    return {"retries": retry.retries, "after": retry.after, "as": retry_as, "then": then}


def _clean_style(style: OrderStyleIn, field: str, is_exit: bool, errors: dict[str, str]) -> dict[str, Any]:
    kind = style.type.strip().upper()
    if kind not in ORDER_TYPES:
        errors[f"{field}.type"] = "Choose MARKET or LIMIT."
    buffer_type = style.buffer_type.strip().lower()
    if not math.isfinite(style.buffer) or (buffer_type == "%" and style.buffer < -50):
        errors[f"{field}.buffer"] = "Use a buffer of -50% or more; below 0 the limit sits away from the market."
    if buffer_type not in BUFFER_TYPES:
        errors[f"{field}.buffer_type"] = "Choose % or pts."
    if not 0 <= style.delay <= MAX_DELAY:
        errors[f"{field}.delay"] = f"Use a delay from 0 to {MAX_DELAY} seconds."
    waiting = style.not_filled
    after = waiting.after
    if after is None and style.timeout is not None:
        after = style.timeout
        if not 1 <= after <= MAX_NOT_FILLED_AFTER:
            errors[f"{field}.timeout"] = f"Use a timeout from 1 to {MAX_NOT_FILLED_AFTER} seconds."
    elif after is None:
        after = DEFAULT_NOT_FILLED_AFTER
    elif not 1 <= after <= MAX_NOT_FILLED_AFTER:
        errors[f"{field}.not_filled.after"] = f"Wait from 1 to {MAX_NOT_FILLED_AFTER} seconds for a fill."
    if not 0 <= waiting.reprice <= MAX_REPRICE:
        errors[f"{field}.not_filled.reprice"] = f"Re-price from 0 to {MAX_REPRICE} times."
    then = (waiting.then or ("market" if is_exit else "cancel")).strip().lower()
    if then not in NOT_FILLED_THEN:
        errors[f"{field}.not_filled.then"] = "Choose market, cancel or keep."
    chase = waiting.chase if math.isfinite(waiting.chase) else -1
    chase_type = waiting.chase_type.strip().lower()
    if chase_type not in BUFFER_TYPES:
        errors[f"{field}.not_filled.chase_type"] = "Choose % or pts."
    if chase < 0 or (chase_type == "%" and chase > MAX_CHASE_PCT):
        errors[f"{field}.not_filled.chase"] = f"Chase from 0 to {MAX_CHASE_PCT} %, or 0 or more points."
    elif chase > 0 and waiting.reprice == 0:
        errors[f"{field}.not_filled.chase"] = "Set at least 1 re-price: each chase uses one."
    buffer = style.buffer if math.isfinite(style.buffer) else 0
    return {
        "type": kind,
        "buffer": buffer,
        "buffer_type": buffer_type,
        "delay": style.delay,
        "not_filled": {
            "after": after,
            "reprice": waiting.reprice,
            "then": then,
            **(
                {"chase": chase, "chase_type": chase_type} if chase > 0 and chase_type in BUFFER_TYPES else {}
            ),
        },
        "rejected": _clean_retry(style.rejected, f"{field}.rejected", is_exit, errors),
        "cancelled": _clean_retry(style.cancelled, f"{field}.cancelled", is_exit, errors),
    }


def _clean_stop(stop: StopOrderIn) -> dict[str, Any]:
    return {"enabled": stop.enabled}


def _clean_levels_check(value: str | None, errors: dict[str, str]) -> str | None:
    if value is None:
        return None
    choice = value.strip().lower()
    if choice not in LEVELS_CHECKS:
        errors["execution.levels_check"] = "Choose close, tick or broker."
        return None
    return choice


def clean_execution(execution: ExecutionIn, errors: dict[str, str]) -> dict[str, Any]:
    product = execution.product.strip()
    product = product.lower() if product.lower() == "auto" else product.upper()
    if product not in PRODUCTS:
        errors["execution.product"] = "Choose auto, INTRADAY, CARRYFORWARD or DELIVERY."
    levels_from = execution.levels_from.strip().lower()
    if levels_from not in LEVELS_FROM:
        errors["execution.levels_from"] = "Choose close or fill."
    return {
        "product": product,
        "entry_order": _clean_style(execution.entry_order, "execution.entry_order", False, errors),
        "exit_order": _clean_style(execution.exit_order, "execution.exit_order", True, errors),
        "sl_order": _clean_stop(execution.sl_order),
        "levels_check": _clean_levels_check(execution.levels_check, errors),
        "levels_from": levels_from,
        "hedge_first": bool(execution.hedge_first),
    }


def levels_check_of(params: dict[str, Any] | None, execution: dict[str, Any] | None) -> str:
    execution = execution or {}
    choice = execution.get("levels_check")
    if choice in LEVELS_CHECKS:
        return choice
    if not (params or {}).get("sl_on_high_low", True):
        return "close"
    stop = execution.get("sl_order")
    return "broker" if isinstance(stop, dict) and stop.get("enabled") is True else "tick"


def asked_levels_check(body: StrategyIn, params: dict[str, Any], execution: dict[str, Any]) -> str:
    asked = body.execution.levels_check if body.execution is not None else None
    if asked is not None and asked.strip().lower() in LEVELS_CHECKS:
        return asked.strip().lower()
    sent_flag = body.params is not None and "sl_on_high_low" in body.params.model_fields_set
    stop = None
    if body.execution is not None and "sl_order" in body.execution.model_fields_set:
        stop = body.execution.sl_order
    sent_stop = stop is not None and "enabled" in stop.model_fields_set
    if not sent_flag and not sent_stop:
        return levels_check_of(params, execution)
    flag = params.get("sl_on_high_low", True) is not False
    if stop is not None and sent_stop and not sent_flag and stop.enabled:
        flag = True
    return levels_check_of({"sl_on_high_low": flag}, {"sl_order": execution.get("sl_order")})


def with_levels_check(
    params: dict[str, Any], execution: dict[str, Any], choice: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    stop = {**(execution.get("sl_order") or {}), "enabled": choice == "broker"}
    return (
        {**params, "sl_on_high_low": choice != "close"},
        {**execution, "sl_order": stop, "levels_check": choice},
    )


def is_delta(params: dict[str, Any] | None) -> bool:
    params = params or {}
    symbol = str(params.get("symbol") or "").strip().upper()
    segment = str(params.get("segment") or "").strip().upper() or None
    return segment == DELTA_SEGMENT or (segment is None and symbol in DELTA_SYMBOLS)


def strategy_currency(params: dict[str, Any] | None) -> str:
    return "USD" if is_delta(params) else "INR"


def product_error(params: dict[str, Any], execution: dict[str, Any]) -> str | None:
    if is_delta(params) and execution.get("product") not in DELTA_PRODUCTS:
        return (
            "Delta Exchange has no intraday or delivery product: positions stay open until you close them. "
            "Choose auto or CARRYFORWARD."
        )
    return None


def account_error(params: dict[str, Any], accounts: list[tuple[str, str]]) -> str | None:
    delta = is_delta(params)
    symbol = str((params or {}).get("symbol") or "").strip().upper()
    for label, broker in accounts:
        if delta and broker not in (DELTA_BROKER, PAPER_BROKER):
            return (
                f"{symbol} trades on Delta Exchange, so every account must be a Delta Exchange account "
                f"or the Paper account. Remove {label}."
            )
        if not delta and broker == DELTA_BROKER:
            return (
                f"{label} is a Delta Exchange account: it can only trade BTC and ETH strategies. Remove it."
            )
    return None


def strategy_kind(links: list, brokers: dict[int, str]) -> str:
    enabled = [brokers.get(link.account_id) for link in links if getattr(link, "enabled", True)]
    paper = any(broker == PAPER_BROKER for broker in enabled)
    real = any(broker is not None and broker != PAPER_BROKER for broker in enabled)
    if real:
        return "live_paper" if paper else "live"
    return "paper" if paper else "none"


def kind_mode(kind: str) -> str:
    return "live" if kind in ("live", "live_paper") else "paper"


def normal_execution(stored: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return clean_execution(ExecutionIn.model_validate(stored or {}), {})
    except ValueError:
        return stored or {}


def clean_accounts(accounts: list[AccountIn], known: set[int], errors: dict[str, str]) -> list[AccountIn]:
    seen: set[int] = set()
    for index, item in enumerate(accounts):
        if item.account_id not in known:
            errors["accounts"] = "Choose accounts that exist."
        elif item.account_id in seen:
            errors["accounts"] = "Add each account once."
        elif item.multiplier < 1:
            errors["accounts"] = "Use a multiplier of 1 or more for every account."
        seen.add(item.account_id)
        try:
            item.leverage = leverage_rules.text(leverage_rules.parse(item.leverage))
        except leverage_rules.LeverageInvalid as exc:
            errors[f"accounts.{index}.leverage"] = exc.message
    return accounts


def perpetual_symbol(params: dict[str, Any] | None) -> str | None:
    if not is_delta(params):
        return None
    symbol = f"{str((params or {}).get('symbol') or '').strip().upper()}USD"
    return symbol if symbol in leverage_rules.PERPETUALS else None


def link_leverage_errors(
    params: dict[str, Any], accounts: list[AccountIn], brokers: dict[int, str]
) -> dict[str, str]:
    errors: dict[str, str] = {}
    for index, item in enumerate(accounts):
        if item.leverage is None:
            continue
        if brokers.get(item.account_id) != DELTA_BROKER:
            errors[f"accounts.{index}.leverage"] = "Leverage is set on Delta Exchange accounts only."
        elif perpetual_symbol(params) is None:
            errors[f"accounts.{index}.leverage"] = "Leverage applies to BTC and ETH strategies only."
    return errors


def leverage_over(value: str | None, maximum, symbol: str) -> str | None:
    if value is None or maximum is None or leverage_rules.parse(value) <= maximum:
        return None
    show = leverage_rules.text
    return f"Delta allows {show(leverage_rules.MINIMUM)}x to {show(maximum)}x on {symbol}."


def run_payload(
    strategy,
    accounts: list,
    run_id: str,
    class_name: str | None,
    fresh: bool = False,
    brokers: dict[int, str] | None = None,
) -> dict[str, Any]:
    params = {**clean_params(ParamsIn.model_validate(strategy.params or {}), {}), "fresh": bool(fresh)}
    execution = clean_execution(ExecutionIn.model_validate(strategy.execution or {}), {})
    choice = levels_check_of(strategy.params, strategy.execution)
    params, execution = with_levels_check(params, execution, choice)
    if is_delta(params) and execution["product"] == "auto":
        execution["product"] = "CARRYFORWARD"
    execution["mode"] = kind_mode(strategy_kind(accounts, brokers or {}))
    execution["accounts"] = [
        {
            "account_id": item.account_id,
            "multiplier": item.multiplier,
            **({"leverage": item.leverage} if getattr(item, "leverage", None) else {}),
        }
        for item in accounts
        if item.enabled
    ]
    created = getattr(strategy, "created_at", None)
    return {
        "strategy_id": str(strategy.id),
        "strategy_uid": getattr(strategy, "uid", None) or "",
        "created_at": created.isoformat() if created is not None else "",
        "run_id": run_id,
        "name": strategy.name,
        "code": strategy.code,
        "class_name": class_name,
        "params": params,
        "execution": execution,
        "autorun": getattr(strategy, "autorun", True) is not False,
    }
